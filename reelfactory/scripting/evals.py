"""Deterministic script metrics shared by telemetry and the offline baseline."""
import json
from pathlib import Path
import re

from . import brief as ad_prompt
from ..domain import fact_check

LATIN_UNITS = ("cm", "mm", "m", "kg", "g", "ml", "L", "GB", "TB", "W", "kW", "V", "USB")


def hindi_purity(segments, allowed_latin=()):
    text = " ".join(f"{segment.vo} {segment.overlay}" for segment in segments)
    terms = sorted({term for term in allowed_latin if term and term.isascii()}, key=len, reverse=True)
    if terms:
        pattern = "|".join(map(re.escape, terms))
        text = re.sub(rf"(?<![^\W\d_])(?:{pattern})(?![^\W\d_])", " ", text, flags=re.I)
    letters = [char for char in text if char.isalpha()]
    devanagari = sum("\u0900" <= char <= "\u097f" or "\ua8e0" <= char <= "\ua8ff" for char in letters)
    return devanagari / len(letters) if letters else 0.0


def allowed_latin(product, brand):
    return (brand.name, product.name_en, product.name_hi, *LATIN_UNITS,
            *(member["facts"]["name_hi"] for member in product.collection_members))


def ungrounded_claims(product, brand, segments, lang):
    """Count unsupported numeric/unit claims identified by the fact checker."""
    return fact_check.check_script(product, brand, segments, lang)["summary"]["ungrounded"]


def hard_rules(segments, product, lang):
    return not ad_prompt.check_guardrails(segments, product, lang)


def length_ratio(segments, product):
    return ad_prompt.spoken_word_count(segments) / ad_prompt.target_word_count(product)


def overlay_length(segments):
    return max((len(segment.overlay.split()) for segment in segments), default=0)


def script_scores(product, brand, segments, lang, *, extra_latin=()):
    return {
        "ungrounded_claims": ungrounded_claims(product, brand, segments, lang),
        "hard_rules": hard_rules(segments, product, lang),
        "length_ratio": length_ratio(segments, product),
        "hindi_purity": hindi_purity(segments, (*allowed_latin(product, brand), *extra_latin))
        if lang == "hi" else None,
        "overlay_length": overlay_length(segments),
    }


def score_output(product, brand, lang, text, *, extra_latin=()):
    """Validate saved JSON and score it, even if its scene plan is invalid."""
    try:
        segments = ad_prompt.parse_segments(text)
    except ValueError:
        return {"shape_valid": False, **dict.fromkeys(
            ("ungrounded_claims", "hard_rules", "length_ratio", "hindi_purity", "overlay_length"))}
    try:
        ad_prompt.validate_segments(segments, ad_prompt.selling_points(product, lang), product, brand, lang)
        shape_valid = True
    except ValueError:
        shape_valid = False
    return {"shape_valid": shape_valid,
            **script_scores(product, brand, segments, lang, extra_latin=extra_latin)}


def score_baseline(cases, destination: Path | None = None):
    """Score (id, product, brand, language, saved JSON) cases and optionally write JSON."""
    report = {"schema": 1, "cases": [
        {"id": identifier, "language": lang, **score_output(product, brand, lang, text)}
        for identifier, product, brand, lang, text in cases
    ]}
    if destination is not None:
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                               encoding="utf-8")
    return report
