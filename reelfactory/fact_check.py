"""Advisory checks of a finished script against the facts the user entered.

The writers are *asked* not to invent prices, warranties or specs, and the
template writer only ever quotes product fields -- but a hand-edited line, a
picked variant or a weaker model can still say "₹999" for a ₹1,499 product or
promise a 5-year warranty nobody offered. Nothing checked the final words
before they were spoken in a video. This module does, deterministically and
offline:

- **ungrounded**: a currency amount, percentage or number-with-unit in the
  narration or on-screen text whose number appears nowhere in the product or
  brand facts;
- **avoid**: a ``product.avoid`` phrase that appears anyway;
- **must_say**: a ``must_say`` phrase missing from the whole script (spoken
  *or* on screen -- either way the viewer gets it).

Everything here is advisory. It never blocks a render: a number can be true
and simply not typed into the product yet, and the call is the user's. It
also cannot catch claims written as words ("two years") -- it reports what it
can verify, not a guarantee that the script is accurate.
"""
from __future__ import annotations

from dataclasses import fields
from datetime import datetime, timezone
import re

from .config import Brand, Product

# Product fields that are *facts*. Script overrides, hashtags and look/intent
# settings are excluded: script_* would ground every number it contains.
_PRODUCT_SKIP = {
    "slug", "dir", "photos", "photo_order", "script_en", "script_hi", "overlay_en", "overlay_hi",
    "hashtags", "tone", "seed", "template", "intent", "cta_action", "target_seconds", "avoid",
    "collection_members",
}
BRAND_FACTS = ("name", "tagline_en", "tagline_hi", "phone", "whatsapp", "city", "address",
               "hours", "instagram", "established")

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_NUMBER = r"\d(?:[\d,]*\d)?(?:\.\d+)?"
_SCALE_WORDS = r"lakh|lac|crore|cr|लाख|करोड़"
_CURRENCY = re.compile(
    rf"(?:₹|\brs\.?|\binr\b|रु\.?|रू\.?)\s*(?P<n>{_NUMBER})(?:\s*(?P<s>{_SCALE_WORDS})\b)?"
    rf"|(?P<n2>{_NUMBER})(?:\s*(?P<s2>{_SCALE_WORDS}))?\s*(?:/-|rupees?\b|रुपये|रुपए|रुपया)",
    re.IGNORECASE)
_PERCENT = re.compile(rf"(?P<n>{_NUMBER})\s*(?:%|percent\b|per cent\b|प्रतिशत|फीसदी|फ़ीसदी)", re.IGNORECASE)
# Each unit belongs to a family, and a claim is grounded only by the same
# number in the same family: "3 days" delivery must not vouch for a "3 year"
# warranty. Latin units need a word boundary ("5 g" yes, "5 great" no).
_FAMILIES = {
    "year": ("years?|yrs?", "साल|वर्ष"),
    "month": ("months?", "महीने|महीना|माह"),
    "day": ("days?", "दिन"),
    "hour": ("hours?|hrs?", "घंटे"),
    "weight": ("kgs?|kilos?|grams?|gms?|g|mg", "किलो|ग्राम"),
    "length": ("mm|cm|m|metres?|meters?|ft|feet|foot|inch(?:es)?", "इंच|फीट|फुट|मीटर|सेमी"),
    "volume": ("ml|l|litres?|liters?", "लीटर"),
    "power": ("watts?|w|kw|mah", ""),
    "count": ("pieces?|pcs|seater|layers?|shelves|shelf|tiers?", "पीस|सीटर|शेल्फ"),
    "scale": ("lakh|lac|crore|cr", "लाख|करोड़"),
}
_UNIT_LATIN = re.compile(rf"(?P<n>{_NUMBER})\s*(?:-\s*)?(?P<u>(?:{'|'.join(v[0] for v in _FAMILIES.values())})\b)",
                         re.IGNORECASE)
_UNIT_HINDI = re.compile(rf"(?P<n>{_NUMBER})\s*(?:-\s*)?(?P<u>{'|'.join(v[1] for v in _FAMILIES.values() if v[1])})")
_SCALE = {"lakh": 100_000, "lac": 100_000, "लाख": 100_000, "crore": 10_000_000, "cr": 10_000_000,
          "करोड़": 10_000_000}


def _family(unit: str) -> str:
    for name, (latin, hindi) in _FAMILIES.items():
        if re.fullmatch(latin, unit, re.IGNORECASE) or (hindi and re.fullmatch(hindi, unit)):
            return name
    return "other"


def _norm(number: str) -> str:
    """'1,999.00' -> '1999'; '0.50' -> '0.5'. Commas are grouping only."""
    whole, _, fraction = number.replace(",", "").partition(".")
    whole, fraction = whole.lstrip("0") or "0", fraction.rstrip("0")
    return f"{whole}.{fraction}" if fraction else whole


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        yield str(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def grounded_facts(product: Product, brand: Brand) -> dict:
    """The facts a claim may rest on, keyed by where they came from."""
    facts = {}
    for f in fields(Product):
        if f.name in _PRODUCT_SKIP:
            continue
        value = getattr(product, f.name, None)
        if value not in (None, "", [], {}):
            facts[f.name] = value
    # A collection reel speaks about its member products' own facts.
    members = [m.get("facts", {}) for m in (product.collection_members or []) if isinstance(m, dict)]
    if members:
        facts["collection_members"] = [
            {k: v for k, v in m.items() if k not in _PRODUCT_SKIP and v not in (None, "", [], {})}
            for m in members
        ]
    for name in BRAND_FACTS:
        value = getattr(brand, name, "")
        if value:
            facts["brand_" + name] = value
    return facts


def _scaled(raw: str, scale_word) -> set:
    values = {_norm(raw)}
    scale = _SCALE.get((scale_word or "").lower())
    if scale:
        values.add(_norm(f"{float(raw.replace(',', '')) * scale:.2f}"))
    return values


def _matches(text: str):
    """(span, matched text, family, candidate numbers) for every claim-shaped
    phrase: money, percentages and number-with-unit. Overlaps go to the
    first kind found, so "₹2 lakh" is one money claim, not money plus a unit."""
    text = text.translate(_DEVANAGARI_DIGITS)
    taken = []
    for kind, pattern in (("money", _CURRENCY), ("percent", _PERCENT), ("unit", _UNIT_LATIN), ("unit", _UNIT_HINDI)):
        for match in pattern.finditer(text):
            span = match.span()
            if any(span[0] < end and start < span[1] for start, end in taken):
                continue
            taken.append(span)
            groups = match.groupdict()
            raw = groups.get("n") or groups.get("n2")
            if kind == "money":
                family, candidates = "money", _scaled(raw, groups.get("s") or groups.get("s2"))
            elif kind == "percent":
                family, candidates = "percent", {_norm(raw)}
            else:
                family = _family(groups["u"])
                candidates = _scaled(raw, groups["u"])
                if family == "scale":
                    family = "money"  # "1.5 lakh" is an amount, usually rupees
            yield span, match.group(0).strip(), family, candidates


def _grounded(facts: dict):
    """(set of (family, number) pairs, set of bare numbers) in the facts.

    A bare number -- one with no recognised unit after it, such as a spec
    written "Load (kg): 100" -- grounds a claim of any kind, since the facts
    give no unit to disagree with."""
    text = " ".join(_strings(facts)).translate(_DEVANAGARI_DIGITS)
    pairs, used = set(), []
    for span, _text, family, candidates in _matches(text):
        used.append(span)
        pairs.update((family, n) for n in candidates)
    bare = {_norm(m.group(0)) for m in re.finditer(_NUMBER, text)
            if not any(start <= m.start() < end for start, end in used)}
    return pairs, bare


def _claims(text: str):
    """(matched text, family, candidate normalised numbers) per claim."""
    for _span, claim, family, candidates in _matches(text):
        yield claim, family, candidates


def _phrases(product: Product, key: str, lang: str | None) -> list:
    if lang:
        values = product.lines(key, lang)
    else:
        values = list(getattr(product, key, []) or []) + list(getattr(product, key + "_hi", []) or [])
    return [v.strip() for v in values if isinstance(v, str) and v.strip()]


def check_script(product: Product, brand: Brand, segments, lang: str | None = None) -> dict:
    """Advisory issues for one script; ``segments`` are ``Segment``s or dicts.

    Each issue carries ``kind`` (ungrounded/avoid/must_say), a 1-based
    ``scene`` and ``field`` (vo/overlay) where it applies, the matched
    ``text`` and a plain ``message``.
    """
    rows = [s if isinstance(s, dict) else {"vo": s.vo, "overlay": s.overlay} for s in segments]
    pairs, bare = _grounded(grounded_facts(product, brand))
    issues = []
    for index, row in enumerate(rows, 1):
        for field_name in ("vo", "overlay"):
            text = str(row.get(field_name) or "")
            for claim, family, candidates in _claims(text):
                if not (candidates & bare or any((family, n) in pairs for n in candidates)):
                    issues.append({
                        "kind": "ungrounded", "scene": index, "field": field_name, "text": claim,
                        "message": f'"{claim}" is not in the product or brand details. '
                                   "Check it, or add the fact to the product first.",
                    })
            lowered = text.lower()
            for phrase in _phrases(product, "avoid", lang):
                if phrase.lower() in lowered:
                    issues.append({
                        "kind": "avoid", "scene": index, "field": field_name, "text": phrase,
                        "message": f'Uses "{phrase}", which this product says to avoid.',
                    })
    combined = " ".join(f"{r.get('vo') or ''} {r.get('overlay') or ''}" for r in rows).lower()
    for phrase in _phrases(product, "must_say", lang):
        if phrase.lower() not in combined:
            issues.append({
                "kind": "must_say", "scene": None, "field": None, "text": phrase,
                "message": f'Does not include "{phrase}", which this product must say.',
            })
    summary = {kind: sum(1 for i in issues if i["kind"] == kind) for kind in ("ungrounded", "avoid", "must_say")}
    summary["total"] = len(issues)
    return {"issues": issues, "summary": summary}


# The creative choices a video was made with. Labels only -- a template name,
# a writer key, a filename tag -- never a model endpoint, voice ID or key.
CREATIVE_TEXT = ("template", "writer", "lang", "aspect", "variant_tag")
_CREATIVE_VALUE = re.compile(r"[\w:. -]{0,60}")


def clean_creative(value) -> dict:
    """Only the known creative fields, as short plain labels; anything else
    (or anything malformed) is dropped rather than trusted."""
    if not isinstance(value, dict):
        return {}
    out = {}
    for key in CREATIVE_TEXT:
        item = value.get(key)
        if isinstance(item, str) and _CREATIVE_VALUE.fullmatch(item):
            out[key] = item
    if isinstance(value.get("whatsapp_safe"), bool):
        out["whatsapp_safe"] = value["whatsapp_safe"]
    return out


def clean_trace_id(value) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{32}", value) and int(value, 16):
        return value.lower()
    return None


def claims_manifest(product: Product, brand: Brand, runs, *, trace_id=None) -> dict:
    """A JSON-ready record of what each script claimed and what it rests on.

    Only fact fields are copied (see ``grounded_facts``): never brand voice,
    model, server URL or key settings, so the manifest is safe to keep with a
    render and share.
    """
    checked = []
    for run in runs:
        segments = run.get("segments", []) if isinstance(run, dict) else []
        lang = run.get("lang") if isinstance(run, dict) else None
        result = check_script(product, brand, segments, lang)
        checked.append({
            "lang": lang, "variant_tag": run.get("variant_tag", "") if isinstance(run, dict) else "",
            "creative": clean_creative(run.get("creative")) if isinstance(run, dict) else {},
            "claims": [claim for seg in segments
                       for name in ("vo", "overlay")
                       for claim, _family_name, _numbers in _claims(str((seg if isinstance(seg, dict) else vars(seg)).get(name) or ""))],
            **result,
        })
        if isinstance(run, dict) and (linked := clean_trace_id(run.get("trace_id"))):
            checked[-1]["trace_id"] = linked
    return {
        "schema": 1,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "product": product.slug,
        "facts": grounded_facts(product, brand),
        "runs": checked,
        **({"trace_id": linked} if (linked := clean_trace_id(trace_id)) else {}),
        "advisory": True,
    }
