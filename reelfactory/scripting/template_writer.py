"""Turns product facts into a spoken ad script, on-screen text, and a Facebook caption.

No network and no LLM at runtime: copy comes from tone-specific templates, and a
per-product seed keeps repeat builds identical while making different products
sound different.
"""
from __future__ import annotations

import random
import re
import zlib

from ..domain.models import Brand, NO_PRICE_INTENTS, OFFER_EARLY_INTENTS, Product
from ..domain.script_rules import Segment

LANGS = ("hi", "en")


# --------------------------------------------------------------------------- copy

HOOKS = {
    "hi": {
        "value": [
            "{name} ढूँढ रहे हैं? इसकी खूबियाँ जानिए।",
            "ख़रीदने से पहले {name} पर एक नज़र डालिए।",
            "क्या {name} आपकी ज़रूरत के लिए सही है?",
        ],
        "premium": [
            "{name} को क़रीब से देखिए।",
            "आइए, {name} की बारीकियाँ जानें।",
        ],
        "trust": [
            "{brand} से जानिए {name} के बारे में।",
            "{name} चुनने से पहले अपनी ज़रूरतों पर बात कीजिए।",
        ],
    },
    "en": {
        "value": [
            "Looking for {name}? Take a look at the details.",
            "Before you buy, take a look at {name}.",
            "Could {name} be right for your needs?",
        ],
        "premium": [
            "Take a closer look at {name}.",
            "Let us walk you through the details of {name}.",
        ],
        "trust": [
            "Get to know {name} from {brand}.",
            "Talk through your needs before choosing {name}.",
        ],
    },
}

REVEALS = {
    "hi": ["पेश है {name}, {brand} की तरफ़ से।", "इसका हल है {name}।"],
    "en": ["Meet the {name}, from {brand}.", "Here is your answer, the {name}."],
}

# Intent-specific openings, used instead of the tone hooks when the intent
# gives us something more specific to say. 'sell' has none: it keeps the
# original tone-based hooks.
INTENT_HOOKS = {
    "hi": {
        "offer": ["{name} का ऑफ़र जानिए।", "{name} पर यह ऑफ़र देखिए।"],
        "launch": ["नया आ गया है, और सबसे पहले आप देख रहे हैं।", "जिसका इंतज़ार था, वो आ गया।"],
        "awareness": ["एक चीज़ है जो हर घर में होनी चाहिए।", "क्या आपको ये पता है?"],
        "footfall": ["एक बार ख़ुद देखिए, फिर फ़ैसला कीजिए।", "आज दुकान पर आइए, फ़र्क़ ख़ुद दिखेगा।"],
        "enquiry": ["{name} के बारे में पूछना चाहते हैं?", "{name} के विकल्पों पर बात कीजिए।"],
        "restock": ["जो ख़त्म हो गया था, वो फिर आ गया है।", "आपका इंतज़ार ख़त्म, स्टॉक आ गया।"],
        "educate": ["ये छोटी सी बात बहुत काम आएगी।", "ख़रीदने से पहले ये जान लीजिए।"],
        "festival": ["{occasion} आ रहा है, तैयारी हो गई?", "इस {occasion} पर कुछ ख़ास कीजिए।"],
    },
    "en": {
        "offer": ["Explore the offer on {name}.", "Here is the offer for {name}."],
        "launch": ["It is here, and you are seeing it first.", "The one you have been waiting for."],
        "awareness": ["There is one thing every home needs.", "Here is something worth knowing."],
        "footfall": ["See it yourself, then decide.", "Come in today and spot the difference."],
        "enquiry": ["Have a question about {name}?", "Let us talk through your options for {name}."],
        "restock": ["The one that sold out is back.", "Your wait is over, it is back in stock."],
        "educate": ["Take a moment to check these details.", "Know this before you buy."],
        "festival": ["{occasion} is coming. Are you ready?", "Make this {occasion} count."],
    },
}

OFFER = {
    "hi": ["और ऑफ़र? {offer}।", "साथ में {offer}।"],
    "en": ["And the offer? {offer}.", "Plus, {offer}."],
}

URGENCY = {
    "hi": {"ends": "ऑफ़र {offer_ends} तक ही।", "stock": "{urgency}।"},
    "en": {"ends": "Only till {offer_ends}.", "stock": "{urgency}."},
}

USP_LEAD = {
    "hi": ["", "साथ में, ", "और सबसे ख़ास बात, ", "इतना ही नहीं, "],
    "en": ["", "Plus, ", "And the best part, ", "On top of that, "],
}

PRICE = {
    "hi": ["और ये सब सिर्फ़ {price} में।", "कीमत? सिर्फ़ {price}।"],
    "en": ["And all of this for just {price}.", "The price? Only {price}."],
}
PRICE_DROP = {
    "hi": ["{old_price} वाला, अब सिर्फ़ {price} में।"],
    "en": ["Was {old_price}. Now just {price}."],
}

PROOF = {
    "hi": {
        "warranty": "{warranty} की वारंटी के साथ।",
        "delivery": "{delivery}।",
        "sizes": "साइज़ मिलेंगे {sizes}।",
        "material": "बना है {material} से।",
    },
    "en": {
        "warranty": "Backed by a {warranty} warranty.",
        "delivery": "{delivery}.",
        "sizes": "Available in {sizes}.",
        "material": "Made from {material}.",
    },
}
# Any spec that is not one of the four above, and any credibility line, is
# already written as a fact -- just speak it as its own sentence.
PROOF_GENERIC = {"hi": "{value}।", "en": "{value}."}

CTA = {
    "hi": [
        "अभी ऑर्डर करें। कॉल या व्हाट्सएप कीजिए {phone} पर।",
        "आज ही मंगवाइए, {phone} पर व्हाट्सएप करें।",
    ],
    "en": [
        "Order now. Call or WhatsApp {phone}.",
        "Get yours today. WhatsApp us on {phone}.",
    ],
}
CTA_NO_PHONE = {
    "hi": ["अभी ऑर्डर करें, नीचे मैसेज कीजिए।"],
    "en": ["Order now. Just send us a message below."],
}

# One closing line per cta_action. Each entry names the context key it needs;
# when that key is empty we fall back to the plain phone/message CTA above so a
# half-filled brand.yaml can never produce "Visit us at ." on screen.
CTA_BY_ACTION = {
    "call": ("phone", {"hi": "अभी कॉल कीजिए {phone} पर।", "en": "Call us now on {phone}."}),
    "whatsapp": ("whatsapp", {"hi": "व्हाट्सएप कीजिए {whatsapp} पर।",
                               "en": "WhatsApp us on {whatsapp}."}),
    "visit": ("address", {"hi": "आज ही आइए — {address}।", "en": "Come and see us at {address}."}),
    "dm": (None, {"hi": "सवाल पूछने के लिए हमें डीएम कीजिए।", "en": "Send us a DM with your questions."}),
    "order_online": ("website", {"hi": "ऑर्डर कीजिए {website} पर।", "en": "Order online at {website}."}),
    "book": (None, {"hi": "अपना स्लॉट अभी बुक कीजिए।", "en": "Book your slot today."}),
    "comment": (None, {"hi": "नीचे कमेंट कीजिए, हम आपको बता देंगे।",
                        "en": "Comment below and we will get back to you."}),
}

# Second phrasings used only by "Rewrite line". They live outside the pools
# above so adding one never changes what an existing product's draft says.
REWRITE_FACT = {"hi": "यह भी जानिए: {value}।", "en": "Worth knowing: {value}."}
REWRITE_ENDS = {"hi": "यह ऑफ़र {offer_ends} तक चलेगा।", "en": "This offer runs until {offer_ends}."}
REWRITE_CTA = {
    "call": {"hi": "बात करनी है? {phone} पर फ़ोन कीजिए।", "en": "Want to talk it through? Phone {phone}."},
    "whatsapp": {"hi": "{whatsapp} पर हमें व्हाट्सएप भेजिए।", "en": "Send us a WhatsApp on {whatsapp}."},
    "visit": {"hi": "ख़ुद आकर देखिए, पता है {address}।", "en": "Drop in and take a look, at {address}."},
    "dm": {"hi": "हमें डीएम भेजिए, हम जवाब देंगे।", "en": "Have a question? Send us a DM."},
    "order_online": {"hi": "{website} पर जाकर ऑर्डर कीजिए।", "en": "Go to {website} to place your order."},
    "book": {"hi": "बुकिंग के लिए हमसे संपर्क कीजिए।", "en": "Get in touch to book your slot."},
    "comment": {"hi": "अपना सवाल नीचे कमेंट में लिखिए।", "en": "Leave your question in the comments below."},
}
REWRITE_CTA_NO_PHONE = {"hi": "ऑर्डर के लिए हमें मैसेज भेजिए।", "en": "Send us a message to place your order."}
REWRITE_RANGE_HOOK = {
    "hi": ["{brand} पर क्या-क्या उपलब्ध है? आइए, हमारी रेंज देखें।", "आइए, {brand} की रेंज पर नज़र डालें।"],
    "en": ["What can you find at {brand}? Let's explore the range.", "Come and explore the range at {brand}."],
}
REWRITE_MEMBER = {
    "hi": ["हमारी रेंज में {name} भी है।", "अब देखिए {name}।", "{name} पर भी नज़र डालिए।"],
    "en": ["Also in the range is {name}.", "Take a look at {name}.", "Then there is {name}."],
}

OVERLAY = {
    "hi": {
        "price": "सिर्फ़ {price}", "cta": "अभी ऑर्डर करें", "cta_phone": "{phone}",
        "offer": "{offer}", "ends": "{offer_ends} तक",
        "visit": "दुकान पर आइए", "dm": "डीएम कीजिए", "book": "स्लॉट बुक करें",
        "comment": "नीचे कमेंट कीजिए", "order_online": "ऑनलाइन ऑर्डर करें",
    },
    "en": {
        "price": "Only {price}", "cta": "Order Now", "cta_phone": "{phone}",
        "offer": "{offer}", "ends": "Till {offer_ends}",
        "visit": "Visit Our Shop", "dm": "DM Us", "book": "Book Your Slot",
        "comment": "Comment Below", "order_online": "Order Online",
    },
}

CAPTION = {
    "hi": (
        "{name}\n\n{bullets}\n\n{offer_line}\n{price_line}"
        "\n\nग्राहक सेवा: {contact}\n\n{tags}"
    ),
    "en": ("{name}\n\n{bullets}\n\n{offer_line}\n{price_line}"
            "\n\nOrder / enquire: {contact}\n\n{tags}"),
}

# Fallback hashtags when no category is set. Deliberately generic -- a local
# business selling anything can post these.
BASE_TAGS = {
    "hi": ["#लोकलबिज़नेस", "#दुकान"],
    "en": ["#smallbusiness", "#shoplocal", "#madeinindia"],
}

# Category -> hashtags, so a restaurant does not get furniture tags. The key is
# matched loosely (substring, case-insensitive) against product/brand category,
# so "steel furniture" still finds "furniture".
CATEGORY_TAGS = {
    "furniture": ["#furniture", "#homedecor", "#interiordesign"],
    "storage": ["#homestorage", "#organisation", "#homedecor"],
    "hardware": ["#hardware", "#construction", "#building"],
    "steel": ["#steel", "#fabrication", "#construction"],
    "roofing": ["#roofing", "#construction", "#homebuilding"],
    "food": ["#foodie", "#homemade", "#foodlover"],
    "restaurant": ["#restaurant", "#foodie", "#dineout"],
    "sweets": ["#sweets", "#mithai", "#festivetreats"],
    "apparel": ["#fashion", "#ootd", "#style"],
    "saree": ["#saree", "#ethnicwear", "#indianfashion"],
    "jewellery": ["#jewellery", "#jewelry", "#accessories"],
    "electronics": ["#electronics", "#gadgets", "#tech"],
    "mobile": ["#smartphone", "#mobiles", "#gadgets"],
    "beauty": ["#beauty", "#skincare", "#selfcare"],
    "salon": ["#salon", "#hairstyle", "#makeover"],
    "fitness": ["#fitness", "#gym", "#healthylifestyle"],
    "education": ["#education", "#coaching", "#students"],
    "coaching": ["#coaching", "#exampreparation", "#students"],
    "realestate": ["#realestate", "#property", "#dreamhome"],
    "automobile": ["#cars", "#automobile", "#autolove"],
    "services": ["#services", "#localservices", "#trustedservice"],
    "medical": ["#healthcare", "#clinic", "#health"],
    "agriculture": ["#farming", "#agriculture", "#kisan"],
}


# --------------------------------------------------------------------------- engine


def build(product: Product, brand: Brand, lang: str, variant: int = 0) -> list[Segment]:
    """Return the ordered segments for one language.

    `variant` picks a different opening from the same pool, leaving every other
    line alone -- the first three seconds are what decides whether anyone keeps
    watching, so that is the part worth testing two ways.
    """
    if lang not in LANGS:
        raise ValueError(f"Unsupported language {lang!r}; expected one of {LANGS}.")

    override = product.script_override(lang)
    ov_text = product.overlay_override(lang)
    if override:
        return [
            Segment("custom", line, ov_text[i] if i < len(ov_text) else _shorten(line))
            for i, line in enumerate(override)
        ]

    if product.collection_members:
        from ..domain.product_sets import member_product
        opening = (f"{brand.name} पर क्या-क्या उपलब्ध है? आइए, हमारी रेंज देखें।" if lang == "hi"
                   else f"What can you find at {brand.name}? Let's explore the range.")
        segments = [Segment("hook", opening, brand.name)]
        for index, member in enumerate(product.collection_members):
            source = member_product(member, product)
            if lang == "hi":
                lead = "शुरुआत करते हैं" if index == 0 else "हमारी रेंज में आगे है"
                introduction = f"{lead} {source.name(lang)}" + (" से।" if index == 0 else "।")
            else:
                lead = "Start with" if index == 0 else "Also in the range is"
                introduction = f"{lead} {source.name(lang)}."
            segments.append(Segment("usp", _member_line(product, brand, source, lang, introduction),
                                    source.name(lang)))
        cta, badge = _cta_line(product, brand, lang, _context(product, brand, lang), random.Random(0))
        return segments + [Segment("cta", cta, badge)]

    rng = random.Random(
        product.seed
        if product.seed is not None
        else zlib.crc32(product.slug.encode("utf-8"))
    )
    ctx = _context(product, brand, lang)
    intent = product.resolve_intent(brand)
    tone = product.tone if product.tone in HOOKS[lang] else "value"
    segs: list[Segment] = []

    pool = _hook_pool(intent, tone, lang, ctx)
    # A stable draw keeps a product's opening repeatable between builds.
    hook = _fmt(pool[(rng.randrange(len(pool)) + variant) % len(pool)], ctx)
    segs.append(Segment("hook", hook, _shorten(hook, 9)))

    reveal = _fmt(rng.choice(REVEALS[lang]), ctx)
    segs.append(Segment("reveal", reveal, product.name(lang)))

    # The deal is the news for some intents, a sweetener for the rest, so it
    # either goes straight after the reveal or down next to the price.
    offer_seg = None
    if product.text("offer", lang):
        offer_line = _fmt(rng.choice(OFFER[lang]), ctx)
        offer_seg = Segment("offer", offer_line, _fmt(OVERLAY[lang]["offer"], ctx))
    if offer_seg and intent in OFFER_EARLY_INTENTS:
        segs.append(offer_seg)
        offer_seg = None

    usps = product.usps(lang)
    if not usps:
        raise ValueError(
            f"{product.slug}: add at least one selling point under 'usp_{lang}' in product.yaml."
        )
    leads = USP_LEAD[lang]
    for i, usp in enumerate(usps):
        lead = leads[i % len(leads)] if i else ""
        segs.append(Segment("usp", _join(lead, usp), _shorten(usp)))

    proof = _proof_line(product, lang)
    if proof:
        segs.append(Segment("proof", proof, _shorten(proof)))

    if offer_seg:
        segs.append(offer_seg)

    if product.price and intent not in NO_PRICE_INTENTS:
        tmpl = PRICE_DROP[lang] if product.old_price else PRICE[lang]
        line = _fmt(rng.choice(tmpl), ctx)
        segs.append(Segment("price", line, _fmt(OVERLAY[lang]["price"], ctx)))

    ends, scarcity = product.text("offer_ends", lang), product.text("urgency", lang)
    if ends or scarcity:
        line = _fmt(URGENCY[lang]["ends" if ends else "stock"], ctx)
        badge = _fmt(OVERLAY[lang]["ends"], ctx) if ends else _shorten(line)
        segs.append(Segment("urgency", line, badge))

    cta, badge = _cta_line(product, brand, lang, ctx, rng)
    segs.append(Segment("cta", cta, badge))
    return segs


def alternates(product: Product, brand: Brand, lang: str, segments: list[Segment], index: int) -> list[Segment]:
    """Offline phrasings for one scene, in a fixed order, from the same facts.

    The list may include the current wording; an empty one means the product
    has no fact behind this beat.
    """
    scene = segments[index]
    ctx = _context(product, brand, lang)
    intent = product.resolve_intent(brand)
    role, options = scene.role, []
    if role == "hook":
        if product.collection_members:
            options = [(_fmt(line, ctx), brand.name) for line in REWRITE_RANGE_HOOK[lang]]
        else:
            tone = product.tone if product.tone in HOOKS[lang] else "value"
            hooks = [_fmt(line, ctx) for line in (*_hook_pool(intent, tone, lang, ctx), *HOOKS[lang][tone])]
            options = [(line, _shorten(line)) for line in hooks]
    elif role == "reveal":
        options = [(_fmt(line, ctx), product.name(lang)) for line in REVEALS[lang]]
    elif role == "offer" and ctx["offer"]:
        options = [(_fmt(line, ctx), ctx["offer"]) for line in OFFER[lang]]
    elif role == "price" and product.price:
        pool = (PRICE_DROP[lang] if product.old_price else []) + PRICE[lang]
        options = [(_fmt(line, ctx), _fmt(OVERLAY[lang]["price"], ctx)) for line in pool]
    elif role == "urgency" and ctx["offer_ends"]:
        options = [(_fmt(line, ctx), _fmt(OVERLAY[lang]["ends"], ctx))
                   for line in (URGENCY[lang]["ends"], REWRITE_ENDS[lang])]
    elif role == "urgency" and ctx["urgency"]:
        options = _fact_options(ctx["urgency"], lang)
    elif role == "proof":
        proof = _proof_line(product, lang)
        options = [(proof, _shorten(proof)), *_fact_options(proof, lang)] if proof else []
    elif role == "cta":
        line, badge = _cta_line(product, brand, lang, ctx, random.Random(0))
        entry = CTA_BY_ACTION.get(product.cta_action or "auto")
        if entry and (entry[0] is None or ctx.get(entry[0])):
            other = _fmt(REWRITE_CTA[product.cta_action][lang], ctx)
            detail = product.text("cta_detail", lang)
            pool = [line, f"{other} {detail}" if detail else other]
        elif ctx["phone"]:
            pool = [_fmt(text, ctx) for text in CTA[lang]]
        else:
            pool = [*CTA_NO_PHONE[lang], REWRITE_CTA_NO_PHONE[lang]]
        options = [(text, badge) for text in pool]
    elif product.collection_members:
        from ..domain.product_sets import scene_member
        if member := scene_member(product, scene.vo):
            name = member.name(lang)
            options = [(_member_line(product, brand, member, lang, line.replace("{name}", name)), name)
                       for line in REWRITE_MEMBER[lang]]
    else:
        usp = _scene_usp(product, lang, segments, index)
        options = [(_join(lead, usp), _shorten(usp)) for lead in USP_LEAD[lang]] if usp else []
    return [Segment(role, vo, " ".join(overlay.split()[:9])) for vo, overlay in dict.fromkeys(options)]


def caption(product: Product, brand: Brand, lang: str) -> str:
    """Facebook post caption with hashtags."""
    usps = product.usps(lang) or product.usps("en")
    bullets = "\n".join(f"✓ {u}" for u in usps)
    if product.price and product.old_price:
        price_line = f"{product.old_price} → {product.price}"
    elif product.price:
        price_line = product.price
    else:
        price_line = ""
    offer_text, ends = product.text("offer", lang), product.text("offer_ends", lang)
    offer_line = f"🎁 {offer_text}" if offer_text else ""
    if offer_line and ends:
        offer_line += f" — {ends}"
    contact_parts = [brand.phone, brand.whatsapp, brand.website]
    if product.cta_action == "visit" and brand.address:
        contact_parts.insert(0, brand.address)
    contact = " | ".join(dict.fromkeys(x for x in contact_parts if x))
    text = CAPTION[lang].format(
        name=product.name(lang),
        bullets=bullets,
        offer_line=offer_line,
        price_line=price_line,
        contact=contact or brand.name,
        tags=" ".join(_hashtags(product, brand, lang)),
    )
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# --------------------------------------------------------------------------- helpers


def _member_line(product: Product, brand: Brand, source: Product, lang: str, introduction: str) -> str:
    """What a collection says about one of its products after introducing it."""
    parts = [introduction, *source.usps(lang)[:1]]
    if source.price and product.resolve_intent(brand) not in NO_PRICE_INTENTS:
        parts.append(str(source.price))
    if source.text("offer", lang) and product.resolve_intent(brand) not in NO_PRICE_INTENTS:
        parts.append(source.text("offer", lang))
    for phrase in source.lines("must_say", lang):
        if phrase not in ". ".join(parts):
            parts.append(phrase)
    return " ".join(part if part.endswith((".", "।", "!", "?")) else part + "." for part in parts)


def _fact_options(fact: str, lang: str) -> list:
    """An already written fact, spoken plainly and with a short lead-in."""
    value = fact.strip(" ।.!?")
    return [(line.replace("{value}", value), _shorten(value)) for line in (PROOF_GENERIC[lang], REWRITE_FACT[lang])]


def _scene_usp(product: Product, lang: str, segments: list[Segment], index: int) -> str:
    """The selling point a scene is about: the one it quotes, else (for a
    ``usp`` beat) the one at the same position."""
    usps = product.usps(lang)
    spoken = segments[index].vo.casefold()
    quoted = next((usp for usp in usps if usp.strip(" ।.!?").casefold() in spoken), "")
    if quoted or segments[index].role != "usp":
        return quoted
    position = sum(s.role == "usp" for s in segments[:index])
    return usps[position] if position < len(usps) else ""


def _hook_pool(intent: str, tone: str, lang: str, ctx: dict) -> list:
    """Intent-specific openings where we have them, tone-based ones otherwise."""
    pool = INTENT_HOOKS[lang].get(intent)
    if intent == "festival" and not ctx.get("occasion"):
        pool = None  # "{occasion} is coming" with no occasion set reads broken
    return pool or HOOKS[lang][tone]


def _cta_line(product: Product, brand: Brand, lang: str, ctx: dict, rng) -> tuple[str, str]:
    """The closing line and its on-screen badge, from cta_action."""
    action = product.cta_action or "auto"
    entry = CTA_BY_ACTION.get(action)
    # Fall back to the plain phone/message CTA when the detail this action needs
    # (an address, a website...) was never filled in.
    if entry and (entry[0] is None or ctx.get(entry[0])):
        line = _fmt(entry[1][lang], ctx)
        detail = product.text("cta_detail", lang)
        if detail:
            line = f"{line} {detail}"
        badge_key = {"call": "cta_phone", "whatsapp": "cta_phone"}.get(action, action)
        badge = _fmt(OVERLAY[lang].get(badge_key, OVERLAY[lang]["cta"]), ctx)
        return line, badge
    if brand.phone or brand.whatsapp:
        return _fmt(rng.choice(CTA[lang]), ctx), _fmt(OVERLAY[lang]["cta_phone"], ctx)
    return _fmt(rng.choice(CTA_NO_PHONE[lang]), ctx), OVERLAY[lang]["cta"]


def _proof_line(product: Product, lang: str) -> str:
    """One line of reassurance, using whichever fact the product actually has."""
    # A credibility point is already written as a finished claim, so it beats
    # anything we could assemble from a spec.
    proofs = product.lines("proof_points", lang)
    if proofs:
        return PROOF_GENERIC[lang].replace("{value}", str(proofs[0]).strip(" ।.!?"))
    facts = PROOF[lang]
    for key in ("warranty", "delivery", "sizes", "material"):
        val = product.spec(key, lang)
        if val:
            return facts[key].replace("{" + key + "}", str(val))
    # Free-form specs have no template to slot into, so speak the value on its
    # own -- but only when it is already a phrase. "40" (from seats: 40) means
    # nothing spoken aloud, while "Free delivery within 10 km" reads perfectly.
    for value in product.spec_items(lang).values():
        if len(value.split()) >= 3:
            return PROOF_GENERIC[lang].replace("{value}", value.strip(" ।.!?"))
    return ""


def _hashtags(product: Product, brand: Brand, lang: str) -> list:
    """The product's own tags first, then category tags, generic tags and the
    city -- deduped and capped so the caption does not turn into tag soup."""
    category = (product.category or brand.category or "").lower()
    matched = [t for key, tags in CATEGORY_TAGS.items() if key in category for t in tags]
    tags = list(product.hashtags) + matched + BASE_TAGS[lang]
    if brand.city:
        slug = re.sub(r"[^a-z0-9]+", "", brand.city.lower())
        if slug:
            tags.append(f"#{slug}")
    return list(dict.fromkeys(tags))[:12]


def _context(product: Product, brand: Brand, lang: str = "en") -> dict:
    return {
        "name": product.name(lang),
        "price": product.price,
        "old_price": product.old_price,
        "material": product.spec("material", lang),
        "sizes": product.spec("sizes", lang),
        "warranty": product.spec("warranty", lang),
        "delivery": product.spec("delivery", lang),
        "offer": product.text("offer", lang),
        "offer_ends": product.text("offer_ends", lang),
        "urgency": product.text("urgency", lang),
        "occasion": product.text("occasion", lang),
        "brand": brand.name,
        "city": brand.city or "",
        "phone": brand.phone or brand.whatsapp,
        "whatsapp": brand.whatsapp or brand.phone,
        "address": brand.address or "",
        "hours": brand.hours or "",
        "website": brand.website or "",
        "instagram": brand.instagram or "",
    }


def _fmt(template: str, ctx: dict) -> str:
    out = template
    for key, val in ctx.items():
        out = out.replace("{" + key + "}", str(val))
    return re.sub(r"\s{2,}", " ", out).strip()


def _join(lead: str, body: str) -> str:
    if not lead:
        return body
    return lead + body[0].lower() + body[1:] if body[:1].isascii() else lead + body


def _shorten(text: str, keep: int = 7) -> str:
    """Trim to a length that still reads in a second, cutting on a word break."""
    clean = re.sub(r"[।.!?]+$", "", text.strip())
    clean = re.sub(r"^(साथ में|और सबसे ख़ास बात|इतना ही नहीं|Plus|And the best part|On top of that)[,\s]+",
                   "", clean, flags=re.IGNORECASE)
    parts = clean.split()
    if len(parts) <= keep + 2:
        return clean
    return " ".join(parts[:keep])


def name_for(product: Product, lang: str) -> str:
    return product.name(lang)
