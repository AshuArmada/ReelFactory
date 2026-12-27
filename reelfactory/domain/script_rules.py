"""Script scene plans and deterministic checks shared by all writers."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re

from .models import Brand, NO_PRICE_INTENTS, OFFER_EARLY_INTENTS, Product
from .product_sets import member_product


@dataclass
class Segment:
    role: str        # hook | reveal | usp | proof | price | cta
    vo: str          # what the voice says
    overlay: str     # short text burned on screen


ALL_ROLES = ["hook", "reveal", "offer", "usp", "proof", "price", "urgency", "cta"]


def selling_points(product: Product, lang: str) -> list[str]:
    usps = product.usps(lang)
    if not usps:
        raise ValueError(f"{product.slug}: add at least one selling point under 'usp_{lang}' in product.yaml.")
    return usps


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
