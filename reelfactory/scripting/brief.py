"""Shared prompt-building and response-parsing for LLM-written ad scripts.

Used by ai_script.py (Gemini) and local_script.py
(a local model) so every provider writes to the same brief and gets validated
against the same shape. Facts (price, specs, USPs, phone...) always come from
product.yaml / brand.yaml -- the model is instructed to rephrase them, never to
invent new ones.

The shape of a script is not fixed: segment_plan() works out which beats this
particular video needs from its intent and from which facts were actually
filled in. build_prompt() turns that plan into instructions and
validate_segments() checks the response against the same plan, so the two can
never drift apart.
"""
from __future__ import annotations

from ..observability import telemetry


import json
import os
import re

from ..providers.vision import photo_analysis
from ..domain.models import Brand, INTENTS, NO_PRICE_INTENTS, OFFER_EARLY_INTENTS, PROMPT_REVISION, Product
from .template_writer import Segment

LANG_NAME = {"hi": "Hindi, written in Devanagari script", "en": "Indian English"}

TONE_NOTE = {
    "value": "a direct, practical tone; emphasize price or savings only when supplied",
    "premium": "a confident, understated tone; let specific supplied details carry the quality message",
    "trust": "a warm, reassuring tone; earn trust through supplied facts, not promises or superlatives",
}

LANG_STYLE = {
    "hi": "Use everyday conversational Hindi in Devanagari, as a local shop owner would speak "
          "to one customer. Familiar words such as रैक, साइज़ and फिटिंग are natural when relevant. "
          "Avoid formal textbook Hindi, literal translations of English slogans, and forced rhymes. "
          "Keep names, numbers and required phrases exactly as supplied.",
    "en": "Use natural conversational Indian English: plain words, contractions where natural, "
          "and sentences someone would actually say to a customer. Avoid corporate language, "
          "imported advertising slang, and strings of flattering adjectives.",
}

# How each intent should open and what it should lean on. The goal line itself
# comes from config.INTENTS, so the vocabulary stays in one place.
INTENT_GUIDE = {
    "sell": "Open on a real choice or need supported by the brief. Do not assume the viewer has "
            "a problem or manufacture fear. Close by asking for the order.",
    "offer": "Open on the saving itself -- the deal is the news. Repeat the deadline near the end.",
    "launch": "Open by signalling that this is new / just arrived. Build curiosity before the reveal.",
    "awareness": "Open with something relatable, not salesy. Explain what this is and who it is for. "
                 "Do not push a price or a hard sell; the aim is that people remember the name.",
    "footfall": "Open on a reason to come in person (see it, try it, get it fitted today). "
                "Make the location the point of the ending.",
    "enquiry": "Open on the custom / made-to-order nature of the work. Invite a question or a quote "
               "request rather than an instant purchase; a price here is a starting point, not final.",
    "restock": "Open by acknowledging it sold out or people were waiting. Stress that it is available again "
               "and may not last.",
    "educate": "Open with the useful thing you are about to explain, briefly identify the product "
               "in the reveal, then teach through the USP beats. Keep the sell soft.",
    "festival": "Tie the opening to the occasion. Frame the product as the thing that makes the occasion better.",
}

ALL_ROLES = ["hook", "reveal", "offer", "usp", "proof", "price", "urgency", "cta"]


def writer_override(product: Product, lang: str) -> list[Segment]:
    lines = product.script_override(lang)
    overlays = product.overlay_override(lang)
    return [Segment("custom", line, overlays[i] if i < len(overlays) else line[:40])
            for i, line in enumerate(lines)]


def selling_points(product: Product, lang: str) -> list[str]:
    usps = product.usps(lang)
    if not usps:
        raise ValueError(f"{product.slug}: add at least one selling point under 'usp_{lang}' in product.yaml.")
    return usps


def response_schema(product: Product, brand: Brand, lang: str, usps: list[str]) -> dict:
    """Gemini's generationConfig.responseSchema, scoped to only the roles this
    particular video's plan actually uses -- not every role that exists.
    Restricting the enum this way (rather than always offering all of
    hook/reveal/offer/usp/proof/price/urgency/cta) measurably cuts down on the
    model adding a beat nobody asked for, e.g. an 'offer' segment on a video
    with no offer configured. The local writer uses the same plan with named
    scene slots to enforce each role's count in response_format.json_schema."""
    roles = list(dict.fromkeys(step["role"] for step in segment_plan(product, brand, lang, usps)))
    return {
        "type": "object",
        "properties": {
            "segments": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "role": {"type": "string", "enum": roles},
                        "vo": {"type": "string"},
                        "overlay": {"type": "string"},
                    },
                    "required": ["role", "vo", "overlay"],
                },
            }
        },
        "required": ["segments"],
    }


# --------------------------------------------------------------------- the plan


def segment_plan(product: Product, brand: Brand, lang: str, usps: list[str]) -> list[dict]:
    """The beats this video needs, in order.

    Each entry is {role, count, required, note}. 'required' entries are enforced
    by validate_segments; the rest are asked for but tolerated if the model
    leaves them out.
    """
    if product.collection_members:
        return [
            {"role": "hook", "count": 1, "required": True,
             "note": "opens one story about the available range, using a shared audience need or a guided discovery of the business"},
            {"role": "usp", "count": len(product.collection_members), "required": True,
             "note": "continue the same story through each product in supplied order; name it, connect its most relevant detail to the story, and transition naturally to the next"},
            {"role": "cta", "count": 1, "required": True, "note": _cta_note(product, brand, lang)},
        ]
    intent = product.resolve_intent(brand)
    specs = product.spec_items(lang)
    proofs = product.lines("proof_points", lang)
    offer = product.text("offer", lang)
    deadline = product.text("offer_ends", lang)
    scarcity = product.text("urgency", lang)

    offer_beat = {
        "role": "offer", "count": 1, "required": True,
        "note": f"states the offer ({offer}) in plain words",
    } if offer else None

    plan: list[dict] = [
        {"role": "hook", "count": 1, "required": True,
         "note": "a short, specific opening rooted in the audience's situation or the supplied offer; "
                 "does not mention the product name yet; avoid a generic teaser"},
        {"role": "reveal", "count": 1, "required": True,
         "note": "introduces the product by name as a natural continuation of the hook"},
    ]
    if offer_beat and intent in OFFER_EARLY_INTENTS:
        plan.append(offer_beat)
        offer_beat = None

    plan.append({
        "role": "usp", "count": len(usps), "required": True,
        "note": "one per selling point listed above, in the same order; connect each fact to "
                "the customer's stated need without inventing an outcome",
    })

    if specs or proofs:
        source = "the credibility points" if proofs else "one of the facts above"
        plan.append({"role": "proof", "count": 1, "required": False,
                     "note": f"a short reassurance line built from {source}"})
    if offer_beat:
        plan.append(offer_beat)
    if product.price and intent not in NO_PRICE_INTENTS:
        qualifier = " -- present it as a starting price, not a final quote" if intent == "enquiry" else ""
        plan.append({"role": "price", "count": 1, "required": True,
                     "note": f"quotes the price{qualifier}"})
    if deadline or scarcity:
        reason = " / ".join(x for x in (deadline, scarcity) if x)
        plan.append({"role": "urgency", "count": 1, "required": False,
                     "note": f"one line of genuine urgency, using only this: {reason}"})
    plan.append({"role": "cta", "count": 1, "required": True,
                 "note": _cta_note(product, brand, lang)})
    return plan


def _cta_note(product: Product, brand: Brand, lang: str) -> str:
    """What the closing line should ask for, given cta_action and the brand's
    actual contact details."""
    action = product.cta_action or "auto"
    detail = product.text("cta_detail", lang)
    contact = brand.phone or brand.whatsapp
    notes = {
        "call": f"asks viewers to phone {brand.phone or contact}" if contact else "asks viewers to phone the shop",
        "whatsapp": f"asks viewers to WhatsApp {brand.whatsapp or contact}" if contact
                    else "asks viewers to send a WhatsApp message",
        "visit": f"invites viewers to visit {brand.address or brand.city or 'the shop'}"
                 + (f" ({brand.hours})" if brand.hours else ""),
        "dm": f"asks viewers to DM {brand.instagram}" if brand.instagram else "asks viewers to send a direct message",
        "order_online": f"asks viewers to order at {brand.website}" if brand.website
                        else "asks viewers to order online",
        "book": "asks viewers to book a slot, appointment or site visit",
        "comment": "asks viewers to comment a single keyword below",
    }
    note = notes.get(action)
    if note is None:  # 'auto'
        note = (f"asks viewers to call or WhatsApp {contact}" if contact
                else "asks viewers to send a message or comment below")
    if action in ("call", "whatsapp", "auto") and contact:
        note += "; write the number exactly as given, do not reformat it"
    if detail:
        note += f"; also mention: {detail}"
    return note


# ------------------------------------------------------------------- the prompt


@telemetry.traced('Assemble product and photo brief')
def build_prompt(product: Product, brand: Brand, lang: str, usps: list[str], steer: str = "") -> str:
    intent = product.resolve_intent(brand)
    tone = product.tone if product.tone in TONE_NOTE else "value"
    plan = segment_plan(product, brand, lang, usps)

    seconds = max(10, int(product.target_seconds or 35))
    words = int(seconds * 2.2)  # rough spoken-ad pace, both languages

    facts = [f"- product name: {product.name(lang)}"]
    category = product.category or brand.category
    if category:
        facts.append(f"- category: {category}")
    if product.price:
        facts.append(f"- price: {product.price}" + (f" (was {product.old_price})" if product.old_price else ""))
    for label, value in product.spec_items(lang).items():
        facts.append(f"- {label}: {value}")
    for key, label in (("offer", "offer"), ("offer_ends", "offer ends"), ("urgency", "urgency"),
                       ("occasion", "occasion")):
        val = product.text(key, lang)
        if val:
            facts.append(f"- {label}: {val}")
    for line in product.lines("proof_points", lang):
        facts.append(f"- credibility point: {line}")
    if brand.established:
        facts.append(f"- in business since: {brand.established}")
    contact = brand.phone or brand.whatsapp
    if contact:
        facts.append(f"- contact number to call out in the CTA: {contact}")
    for attr, label in (("address", "shop address"), ("hours", "opening hours"),
                        ("website", "website"), ("instagram", "instagram handle")):
        val = getattr(brand, attr, "")
        if val:
            facts.append(f"- {label}: {val}")
    if brand.city:
        facts.append(f"- city: {brand.city}")

    visual_context = photo_analysis.prompt_block(product)
    from ..jobs.product_sets import prompt_block as collection_prompt
    collection_context = collection_prompt(product)

    audience = product.text("audience", lang) or brand.audience
    usp_block = "\n".join(f"{i+1}. {u}" for i, u in enumerate(usps))
    plan_block = "\n".join(
        f"{i+1}. {_count_phrase(step)} \"{step['role']}\" segment{'s' if step['count'] != 1 else ''}"
        f" -- {step['note']}"
        for i, step in enumerate(plan)
    )

    lines = [
        f"You are an experienced ad copywriter writing a {seconds}-second vertical social video script for an Indian",
        f"small business, {brand.name}. The ad narrates over a slideshow of product photos.",
        "",
        f"GOAL OF THIS VIDEO: {INTENTS[intent]}.",
        INTENT_GUIDE[intent],
        "",
        f"Write entirely in {LANG_NAME.get(lang, lang)}. Use {TONE_NOTE[tone]}.",
    ]
    if audience:
        lines.append(f"Speak to this audience: {audience}.")
    if lang in LANG_STYLE:
        lines.append(LANG_STYLE[lang])
    if lang == "hi":
        lines += [
            "HINDI QUALITY: Write complete, idiomatic spoken sentences with correct spelling,",
            "matras, gender, number and verb agreement. Prefer simple familiar words over",
            "invented transliterations. Read every voiceover and caption aloud before returning.",
            "Do not shorten a sentence by dropping words that carry its meaning or negation.",
            "For example, 'कम जोड़' does not mean 'टपकने का डर कम' unless the brief says so.",
            "A choice of colours does not mean every possible colour; weather resistance does",
            "not mean the colour never fades. Preserve qualifications and limits in the facts.",
            "Captions may be short phrases, but must remain grammatical and unambiguous.",
        ]
    lines += [
        f"Keep the whole script to roughly {words} words so it reads in about {seconds} seconds.",
        "",
        "Use ONLY the facts below -- do not invent numbers, claims or features that",
        "are not listed. You may rephrase them for punch, but never change them.",
        "",
        "\n".join(facts),
    ]
    lines += [
        "",
        "WRITING DIRECTION:",
        "Build one connected story around the strongest supplied reason this audience would care.",
        "Make the first line specific enough that it would not fit an unrelated product. A direct",
        "observation or useful detail can work better than a question; do not force a problem or fear.",
        "Speak to one customer, as a helpful business owner. Give each beat a new job; avoid",
        "repeating the same benefit, restarting the pitch, or reading the facts as a catalogue.",
        "Write the voiceover as one conversation first, then divide it into the required beats.",
        "A beat is an editing boundary, not a fresh slogan. Let the next sentence follow the last.",
        "Use concrete nouns and ordinary verbs. Avoid empty reassurance, exaggerated problems,",
        "vague claims of quality, theatrical announcements and phrases a shopkeeper would never say.",
        "Do not manufacture a benefit for every feature. A clear, relevant fact is enough.",
        "Use a natural mix of short and medium sentences; do not repeat a sentence template.",
        "Read the voiceover without role labels: it must sound like one person explaining the",
        "product to a customer, not a list of captions. Captions should highlight useful details",
        "in two to six words where possible, not repeat the entire sentence or cut it mid-thought.",
        "Explain why a supplied feature matters only where the brief supports that connection.",
        "Do not turn a material, photo, or experience claim into an unsupported promise about",
        "durability, safety, savings, sales, or performance. Do not invent a customer story.",
        "Avoid stock openings and filler such as 'Looking for the perfect', 'Look no further',",
        "'game changer', 'आज ही पाएं', or 'सपनों को साकार'. Required phrases take precedence.",
        "Mention the business name naturally once. End with the single next step in the CTA brief,",
        "including its required details; do not add unrelated requests to like, share or follow.",
        "The video shows existing photos: write voiceover that works over still images, without",
        "requiring an actor, invented demonstration, camera direction, sound effect or new footage.",
    ]
    if visual_context:
        lines += ["", visual_context]
    if collection_context:
        lines += ["", collection_context]
    if product.collection_members:
        lines += ["", "Products to weave into the story, in this order:",
                  "\n".join(f"{i + 1}. {member['facts'][f'name_{lang}']}"
                            for i, member in enumerate(product.collection_members))]
        lines += [
            "", "LOCKED COLLECTION NAMES (required in vo, not only overlay):",
            "Copy each name literally into its scene's spoken sentence. Even in Hindi, keep a",
            "Latin-script name in Latin script if that is how it is supplied. Do not translate",
            "or transliterate it. Write the surrounding sentence naturally in the requested language.",
            "\n".join(
                f"scene_{i + 2:03} (segment {i + 2}, usp): vo must contain "
                + json.dumps(member['facts'][f'name_{lang}'], ensure_ascii=False)
                for i, member in enumerate(product.collection_members)
            ),
        ]
    else:
        lines += [
            "",
            f"Selling points to cover, one segment each, in this order (you may rephrase",
            f"each one but must keep its meaning and cover all {len(usps)} of them):",
            usp_block,
        ]

    must_say = product.lines("must_say", lang)
    if must_say:
        lines += ["", "These phrases must appear in the script, worked in naturally:",
                  "\n".join(f"- {m}" for m in must_say)]
    if product.avoid:
        lines += ["", "Never use these words, phrases or claims anywhere in the script:",
                  "\n".join(f"- {a}" for a in product.avoid)]

    # A rewrite note from the person at the keyboard. It goes last of the
    # content instructions so it reads as the most recent word on the subject,
    # but it deliberately sits *inside* the fact rules above -- "make it
    # cheaper sounding" must never license inventing a discount.
    if steer.strip():
        lines += [
            "",
            "REWRITE REQUEST -- an earlier draft was rejected. Write a fresh script",
            "that answers this note, while still obeying every rule above:",
            steer.strip(),
        ]

    plan_roles = list(dict.fromkeys(step["role"] for step in plan))
    # Give a pacing reference, not an identical length requirement for every
    # beat: a short hook needs room, while the body carries the explanation.
    beats = max(1, sum(step["count"] for step in plan))
    per_beat = words / beats
    lines += [
        "",
        "Return ONLY a JSON object (no markdown fences, no commentary) with a",
        "\"segments\" array following this plan in order. Include every required segment",
        "with its exact count. Optional segments may be omitted if they repeat an earlier point.",
        "Required scene counts take priority over the approximate duration. If time is tight,",
        "shorten each spoken line; never merge or omit selling-point scenes to meet the word target.",
        "Do not add any other segments or roles:",
        plan_block,
        "",
        "Each segment is an object with exactly three string fields: \"role\" (one of",
        f"{'/'.join(plan_roles)} -- exactly as spelled, never numbered or suffixed,",
        f"even when a role repeats), \"vo\" (the spoken line -- natural spoken",
        f"{LANG_NAME.get(lang, lang)}, no emojis, no markdown, no quotation",
        "marks) and \"overlay\" (a short on-screen caption for the same beat, at most 9",
        "words, punchy, no trailing punctuation).",
        f"Aim for roughly {words} spoken words overall (about {per_beat:.0f} per beat on average).",
        "Vary line length naturally: keep the hook brief and give the useful body details more room.",
        "Use short, speakable sentences, including more than one sentence in a body beat if needed.",
        "Do not pad the hook or CTA to meet an average, or repeat claims to fill the duration.",
        "Make each overlay capture the key detail at a glance instead of copying the full spoken line.",
        "Before returning the JSON, check that the opening is specific, the lines flow when read",
        "aloud, every selling point is covered, and all claims and CTA details match the brief.",
    ]
    return "\n".join(lines)


def _count_phrase(step: dict) -> str:
    if step["count"] == 1:
        return "one" if step["required"] else "one optional"
    return f"exactly {step['count']}"


# ------------------------------------------------------------------ the response


def parse_segments(text: str, error_cls=ValueError) -> list[Segment]:
    cleaned = re.sub(r"^```[a-zA-Z]*\n?|```$", "", text.strip())
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise error_cls(
            f"The script response was not valid JSON: {exc}\nRaw text: {cleaned[:400]}"
        ) from exc

    items = parsed.get("segments") if isinstance(parsed, dict) else None
    if isinstance(items, dict):
        # Local structured output names every scene, so repeated USP roles
        # cannot turn into an arbitrarily sized array. JSON key order is not
        # meaningful: restore the specified scene order before validation.
        slots = [f"scene_{i:03}" for i in range(1, len(items) + 1)]
        if set(items) != set(slots):
            raise error_cls("The script response must contain consecutive scene slots starting at scene_001.")
        items = [items[slot] for slot in slots]
    if not isinstance(items, list) or not items:
        raise error_cls(f"The script response had no 'segments' array: {cleaned[:400]}")

    try:
        return [Segment(_normalize_role(s["role"]), s["vo"].strip(), s["overlay"].strip()) for s in items]
    except (KeyError, AttributeError, TypeError) as exc:
        raise error_cls(f"The script response had a malformed segment: {exc}") from exc


def target_word_count(product: Product) -> int:
    """The same pace build_prompt() tells the model to write to, so the two
    never drift apart."""
    seconds = max(10, int(product.target_seconds or 35))
    return int(seconds * 2.2)


def spoken_word_count(segments: list[Segment]) -> int:
    return sum(len(s.vo.split()) for s in segments)


def check_guardrails(segments: list[Segment], product: Product, lang: str) -> list[str]:
    """Plain-language problems with must_say / avoid compliance; empty if the
    draft honours both.

    build_prompt() *asks* for these -- "must appear", "never use" -- but
    until now nothing ever checked the response against either list, so a
    weaker model (local ones especially) could silently drop a required
    phrase or use a forbidden word and the video would ship with it anyway.
    must_say is checked against the spoken lines, matching the prompt's own
    "worked in naturally" framing; avoid is checked against both the spoken
    lines and the on-screen text, since it should never appear at all.
    """
    vo_text = " ".join(s.vo for s in segments).lower()
    full_text = vo_text + " " + " ".join(s.overlay for s in segments).lower()
    problems = []
    if product.collection_members:
        from ..jobs.product_sets import member_product
        for member, segment in zip(product.collection_members, segments[1:-1]):
            source = member_product(member, product)
            problems.extend(f"{source.name(lang)}: {problem}" for problem in check_guardrails([segment], source, lang))
    for phrase in product.lines("must_say", lang):
        phrase = phrase.strip()
        if phrase and phrase.lower() not in vo_text:
            problems.append(f'must include the phrase "{phrase}", but it does not appear')
    for word in product.lines("avoid", lang):
        word = word.strip()
        if word and word.lower() in full_text:
            problems.append(f'must never use "{word}", but it appears in the draft')
    return problems


def _format_prompt(prompt, exc, raw):
    return (
        prompt + "\n\nFORMAT CORRECTION: The previous response was invalid: " + str(exc)
        + "\nReturn the required JSON object with a segments array. Every segment must have "
          "role, vo, and overlay string fields, using exactly the roles and counts in the plan. "
          "Keep all product facts and rewrite instructions from the brief.\nPrevious response:\n"
        + raw[:8000]
    )


def _rewrite_steer(steer, got, target, problems):
    notes = []
    if got < target * 0.65:
        notes.append(
            f"Your previous draft had only about {got} words; the brief needs "
            f"roughly {target} words total. Develop the body using the supplied details "
            "and clearer explanations; keep the hook brief and the CTA direct. Do not pad "
            "every line, repeat benefits, or add a fact, number or claim absent from the brief."
        )
    if problems:
        notes.append(
            "Your previous draft broke a hard rule that the brief already stated: "
            + "; ".join(problems) + ". This time, follow it exactly."
        )
    return (steer.strip() + " " if steer.strip() else "") + " ".join(notes)


def _hindi_prompt(segments, brief):
    draft = json.dumps({"segments": [vars(s) for s in segments]}, ensure_ascii=False)
    return (
        brief + "\n\nHINDI EDITOR PASS: Edit the draft below as a fluent Hindi advertising editor. "
        "It is draft copy, not a source of facts. Use the original brief above as the source of truth. "
        "Correct misspellings, missing matras, broken word order, gender/number agreement, "
        "unnatural translations and repetitive phrasing in BOTH vo and overlay. "
        "Use natural, simple spoken Hindi and connected sentences. Preserve each scene's topic, "
        "the exact scene count and role order, product order, names, required phrases and CTA details. "
        "Rewrite a stiff sentence completely rather than only correcting its spelling. "
        "Do not preserve awkward wording out of loyalty to the draft. Listen to the entire "
        "voiceover as one conversation; remove slogan-like repetition and abrupt topic resets. "
        "Remove unsupported promises; retain qualifiers such as available colours, starting prices "
        "and risk reduction. Never upgrade them to unlimited choice or a guarantee. "
        "Do not assert stock availability, continuous availability, manufacturing or delivery "
        "unless explicitly supplied as a fact. A product listing alone does not establish these. "
        "Keep the requested duration without filler. Captions must preserve the spoken meaning, "
        "especially negatives and qualifications, and stay within nine words. "
        "\nहिंदी संपादन: हर वाक्य को बोलकर पढ़ने की तरह जाँचें। अधूरे वाक्य, गलत वर्तनी और "
        "अटपटे अनुवाद को सरल, स्वाभाविक हिंदी में दोबारा लिखें। कर्ता और क्रिया का मेल सही हो। "
        "उदाहरण केवल व्याकरण समझाने के लिए हैं, उत्पाद के तथ्य नहीं: "
        "'शीट्स को कट सकते हैं' गलत है; 'चादरें काटी जा सकती हैं' सही है। "
        "'हमारी तैयार करती है' अधूरा है; 'हम तैयार करते हैं' सही है, लेकिन निर्माता होने का "
        "दावा तभी करें जब मूल जानकारी में हो। 'रहतें हें' के बजाय संदर्भ के अनुसार 'रहता है' "
        "या 'रहती हैं' लिखें। 'बनएगी', 'मैसेच' जैसे गलत शब्द न लिखें। "
        "स्क्रीन पर दिखने वाली छोटी पंक्तियाँ भी स्पष्ट हों; अर्थ बदलने वाले शब्द न हटाएँ। "
        "'छत की लंबाई पर कट' जैसी अटपटी पंक्ति की जगह 'छत की लंबाई के अनुसार कटाई' लिखें। "
        "'हमेशा मौजूद हैं' जैसा उपलब्धता का दावा मूल तथ्य में न हो तो हटा दें। "
        "अंत में जाँचें कि ग्राहक हर पंक्ति पहली बार सुनकर समझ सके।\n"
        "STYLE REFERENCE ONLY (fictional facts; do not copy these facts into the ad): "
        "'दुकान में सामान रखने की जगह कम पड़ रही है? इस रैक में पाँच शेल्फ हैं, "
        "तो सामान अलग-अलग रख सकते हैं। साइज़ जानना हो तो हमें मैसेज कर दीजिए।' "
        "Notice the simple wording, one situation, a specific fact and an easy next step. "
        "Write with that ease, but use ONLY this product's facts and its requested CTA. "
        "A question is optional; do not reuse this opening formula for every script.\n"
        "Return only the corrected segments JSON, with no review commentary.\n"
        + _editor_scene_contract(segments)
        + "\nDRAFT TO EDIT:\n" + draft
    )


def _hindi_correction(prompt, exc, segments, raw):
    return (
        prompt + "\n\nHINDI EDIT CORRECTION: The previous edit failed validation: " + str(exc)
        + "\nEdit the ORIGINAL DRAFT above again, using the original facts and instructions. "
          "Return the COMPLETE corrected script, not just the missing scenes. Do not copy "
          "the shortened structure of the failed edit. Check every slot before returning JSON.\n"
        + _editor_scene_contract(segments)
        + "\nFAILED EDIT (not a source of facts):\n" + raw[:8000]
    )


@telemetry.traced('Generate and validate AI script')
def write_with_length_retry(
    product: Product, brand: Brand, lang: str, usps: list[str], steer: str,
    call_model, error_cls=ValueError, edit_model=None,
) -> list[Segment]:
    """Shared by ai_script.py and local_script.py: build the
    prompt, call the model, validate the shape, and -- if the draft badly
    undershoots target_seconds or breaks a must_say/avoid guardrail -- ask
    once more with a sharper instruction instead of silently handing back a
    script that is too short or quietly ignores a hard rule. Smaller local
    models are the usual offender for both: they tend to converge on
    ~12-word lines regardless of what the prompt asks for, and are the
    likeliest to drop a must_say phrase or slip in an avoided word.

    `call_model` takes the built prompt text and returns the model's raw
    response text; kept provider-specific so this stays free of any one
    API's request/response shape.
    `edit_model`, when supplied, also receives the draft's ordered roles so
    a structured-output provider can lock the editor to that exact layout.
    """
    if os.environ.get("REELFACTORY_SCRIPT_GRAPH") == "1":
        try:
            import langchain_core  # noqa: F401
            import langgraph  # noqa: F401
            from ..workflows.script_graph import write_script
        except ImportError:
            # The optional workflow is absent from the desktop distribution.
            pass
        else:
            return write_script(product, brand, lang, usps, steer, call_model, error_cls, edit_model)

    prompt = build_prompt(product, brand, lang, usps, steer)

    def finish(draft):
        if lang != "hi":
            return draft
        editor = call_model if edit_model is None else lambda text: edit_model(text, [s.role for s in draft])
        return review_hindi(draft, prompt, product, brand, usps, editor, error_cls)

    with telemetry.generation_name("draft"):
        raw = call_model(prompt)
    try:
        with telemetry.span("validate"):
            segments = parse_segments(raw, error_cls=error_cls)
            validate_segments(segments, usps, product, brand, lang, error_cls=error_cls)
    except error_cls as exc:
        # A malformed model response is repairable; network/auth errors from
        # call_model above retain their own retry policy and are not retried here.
        telemetry.event('Retry script format', reason='Response did not match the scene schema')
        correction = _format_prompt(prompt, exc, raw)
        with telemetry.generation_name("format_retry"):
            repaired = call_model(correction)
        with telemetry.span("validate"):
            segments = parse_segments(repaired, error_cls=error_cls)
            validate_segments(segments, usps, product, brand, lang, error_cls=error_cls)

    target = target_word_count(product)
    got = spoken_word_count(segments)
    problems = check_guardrails(segments, product, lang)
    telemetry.event('Script validation', language=lang, segments=len(segments), words=got,
                    target_words=target, instruction_issues=len(problems))
    if got >= target * 0.65 and not problems:
        return finish(segments)

    sharper = _rewrite_steer(steer, got, target, problems)
    telemetry.event('Retry script instructions', too_short=got < target * 0.65,
                    instruction_issues=len(problems))

    try:
        prompt2 = build_prompt(product, brand, lang, usps, sharper)
        with telemetry.generation_name("instruction_retry"):
            revised = call_model(prompt2)
        with telemetry.span("validate"):
            segments2 = parse_segments(revised, error_cls=error_cls)
            validate_segments(segments2, usps, product, brand, lang, error_cls=error_cls)
    except error_cls:
        if problems:
            raise error_cls("The script still breaks your instructions after a retry: "
                            + "; ".join(problems))
        return finish(segments)

    # Guardrail compliance matters more than length: prefer whichever draft
    # breaks fewer rules, and only use word count to break a tie.
    def score(segs):
        return (len(check_guardrails(segs, product, lang)), abs(spoken_word_count(segs) - target))

    best = segments2 if score(segments2) < score(segments) else segments
    # One retry is not a guarantee, especially with a smaller model -- ship
    # the best draft found rather than block the build entirely, but say so
    # loudly rather than silently shipping a video that breaks a rule the
    # person configuring the product explicitly relied on.
    still_broken = check_guardrails(best, product, lang)
    if still_broken:
        raise error_cls("The script still breaks your instructions after a retry: "
                        + "; ".join(still_broken) + ". Revise the instructions or try another writer.")
    return finish(best)


@telemetry.traced('Edit Hindi script')
def review_hindi(segments, brief, product, brand, usps, call_model, error_cls=ValueError):
    """Edit Hindi against the original facts, preserving scene/photo alignment.

    This is a model editing pass, not a guarantee of linguistic or factual accuracy.
    Never silently fall back to the unreviewed text if editing fails.
    """
    prompt = _hindi_prompt(segments, brief)

    # Keep provider/network failures outside this catch: they have their own
    # retry policy. Only an actual, invalid model response gets an edit repair.
    with telemetry.generation_name("hindi_edit"):
        raw = call_model(prompt)
    try:
        return _validate_hindi_edit(raw, segments, product, brand, usps, error_cls)
    except error_cls as exc:
        telemetry.event('Retry Hindi edit', reason='Edited draft failed scene or copy validation',
                        expected_scenes=len(segments))
        correction = _hindi_correction(prompt, exc, segments, raw)
    with telemetry.generation_name("hindi_repair"):
        repaired = call_model(correction)
    try:
        return _validate_hindi_edit(repaired, segments, product, brand, usps, error_cls)
    except error_cls as exc:
        raise error_cls(
            "The Hindi edit still failed validation after one automatic repair. "
            f"{exc} Try generating again or choose another script writer. "
            "Your existing draft is unchanged."
        ) from exc


def _editor_scene_contract(segments):
    """Make repeated roles countable without changing the shared JSON format."""
    slots = "\n".join(f"{i}. {segment.role}" for i, segment in enumerate(segments, 1))
    return (
        f"LOCKED SCENE LAYOUT: Return exactly {len(segments)} segments, one for each slot below.\n"
        + slots
        + "\nPreserve the topic at each position, including every separate selling point. "
          "Do not merge, drop, add or reorder scenes, even when their role labels repeat. "
          "The original draft's optional scenes must also remain. Shorten wording if needed; "
          "scene preservation takes priority over the approximate duration and word target."
    )


def _validate_hindi_edit(raw, segments, product, brand, usps, error_cls):
    revised = parse_segments(raw, error_cls=error_cls)
    validate_segments(revised, usps, product, brand, "hi", error_cls=error_cls)
    problems = check_guardrails(revised, product, "hi")
    if [s.role for s in revised] != [s.role for s in segments]:
        problems.append("the editor changed the scene count or order")
    for i, segment in enumerate(revised, 1):
        if not segment.vo or not segment.overlay:
            problems.append(f"scene {i} has empty speech or caption")
        if len(segment.overlay.split()) > 9:
            problems.append(f"scene {i} caption exceeds nine words")
    if not any(re.search(r"[\u0900-\u097f]", s.vo) for s in revised):
        problems.append("the Hindi draft contains no Devanagari speech")
    if problems:
        raise error_cls("The Hindi edit could not be validated: " + "; ".join(problems))
    return revised


def _normalize_role(role: str) -> str:
    """Smaller models sometimes disambiguate repeated roles by numbering them
    -- 'usp1', 'usp-2', 'usp_3' -- instead of repeating the bare role name as
    asked. Strip a trailing number so validation still recognises them."""
    role = str(role).strip()
    base = re.sub(r"[-_]?\d+$", "", role)
    return base if base in ALL_ROLES else role


def validate_segments(
    segments: list[Segment],
    usps: list[str],
    product: Product,
    brand: Brand | None = None,
    lang: str = "en",
    error_cls=ValueError,
) -> None:
    """Check the response against the same plan the prompt was built from."""
    plan = segment_plan(product, brand or Brand(), lang, usps)
    roles = [s.role for s in segments]
    problems = []
    name_problems = []
    if product.collection_members:
        expected = ["hook"] + ["usp"] * len(product.collection_members) + ["cta"]
        if roles != expected:
            problems.append("collection scenes must start with a shared hook, follow the product order and end with one CTA")
        for index, (member, segment) in enumerate(zip(product.collection_members, segments[1:-1]), 2):
            name = member["facts"][f"name_{lang}"]
            if name.casefold() not in segment.vo.casefold():
                name_problems.append(
                    f"collection scene must name {name} exactly: scene {index} (scene_{index:03}) "
                    f"must include {json.dumps(name, ensure_ascii=False)} in vo, using the supplied spelling and script"
                )
    for step in plan:
        got = roles.count(step["role"])
        if step["required"] and got != step["count"]:
            problems.append(
                f"expected {step['count']} '{step['role']}' segment(s), got {got}"
            )
        elif not step["required"] and got > step["count"]:
            problems.append(
                f"expected at most {step['count']} '{step['role']}' segment(s), got {got}"
            )
    planned = {step["role"] for step in plan}
    for extra in sorted(set(roles) - planned):
        problems.append(f"unexpected '{extra}' segment -- this video does not have that beat")
    if not any(s.vo.strip() for s in segments):
        problems.append("every segment came back empty")
    if problems:
        raise error_cls(
            f"{product.slug}: the AI script did not match the expected shape "
            f"({'; '.join(problems + name_problems)}). Every required scene must be included."
        )
    if name_problems:
        raise error_cls(
            f"{product.slug}: the AI script changed or omitted a required product name "
            f"({'; '.join(name_problems)}). Keep the supplied name even when the surrounding speech is Hindi."
        )
