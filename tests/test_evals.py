"""The checked-in goldens contain fictional products and static scripts."""
from dataclasses import asdict
import json
import os
from pathlib import Path

import pytest

from reelfactory import evals
from reelfactory.config import Brand, INTENTS, Product
from reelfactory.pipeline.options import WriterOptions
from reelfactory.script import Segment
from reelfactory.scripting.service import build_segments


GOLDEN = Path(__file__).parent / "evals" / "golden" / "scripts.json"
CASES = json.loads(GOLDEN.read_text(encoding="utf-8"))
BRAND = Brand(name="Fable Workshop")


def saved_case(case, root=Path(".")):
    identifier, lang = case["id"], case["language"]
    product = Product(identifier, root, photos=[], **case["product"])
    return identifier, product, BRAND, lang, json.dumps({"segments": case["segments"]})


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_saved_script_scores(case):
    _, product, brand, lang, text = saved_case(case)
    scores = evals.score_output(product, brand, lang, text)
    assert scores["shape_valid"]
    assert scores["ungrounded_claims"] == 0
    assert scores["hard_rules"]
    assert 0.65 <= scores["length_ratio"] <= 1.25
    assert scores["overlay_length"] <= 9
    assert scores["hindi_purity"] >= 0.95 if lang == "hi" else scores["hindi_purity"] is None


def test_baseline_is_deterministic_and_json_serializable(tmp_path):
    assert len(CASES) == 24
    assert {case["product"]["intent"] for case in CASES} == set(INTENTS)
    path = tmp_path / "baseline.json"
    expected = evals.score_baseline(map(saved_case, CASES), path)
    first = path.read_bytes()
    assert expected == json.loads(first)
    assert expected == evals.score_baseline(map(saved_case, CASES), path)
    assert path.read_bytes() == first


def test_scores_flag_unsupported_numeric_claims_and_hard_rules():
    _, product, brand, _, _ = saved_case(CASES[0])
    segments = [Segment("hook", "Pay ₹790 for the lamp. Capacity is 12 kg.", "Guaranteed delivery"),
                Segment("cta", "The description says waterproof.", "A very long line of words that will not fit here")]
    product.avoid = ["guaranteed"]
    product.must_say = ["bring the lamp"]
    scores = evals.script_scores(product, brand, segments, "en")
    assert scores["ungrounded_claims"] == 1  # The weight is unsupported. The price is grounded.
    assert not scores["hard_rules"]
    assert scores["overlay_length"] == 11


@pytest.mark.parametrize("text", ["invalid JSON", '{"segments":[{"role":"hook","vo":"Hi","overlay":"Hi"}]}'])
def test_shape_checks_format_and_plan(text):
    _, product, brand, lang, _ = saved_case(CASES[0])
    assert not evals.score_output(product, brand, lang, text)["shape_valid"]


def test_hindi_purity_uses_letter_count_and_whole_allowed_terms():
    segments = [Segment("hook", "अ आ Fable Kit 12kg", "इ बात")]
    assert evals.hindi_purity(segments, ("Fable Kit", "kg")) == 1
    mixed = [Segment("hook", "अ kgx café", "")]
    assert evals.hindi_purity(mixed, ("kg",)) == pytest.approx(1 / 8)
    assert evals.hindi_purity([Segment("hook", "123 👋", "")]) == 0


@pytest.mark.evals
def test_live_golden_baseline(tmp_path):
    if os.getenv("REELFACTORY_LIVE_EVALS") != "1":
        pytest.skip("Set REELFACTORY_LIVE_EVALS=1 to run paid or local model calls.")
    writer = os.getenv("REELFACTORY_EVAL_WRITER", "ai")
    if writer not in {"ai", "local", "inception"}:
        pytest.fail("Choose ai, local, or inception for REELFACTORY_EVAL_WRITER.")
    cases = []
    for case in CASES:
        identifier, product, brand, lang, _ = saved_case(case, tmp_path)
        if writer == "inception" and lang == "hi":
            continue
        draft = build_segments(product, brand, lang, WriterOptions(script=writer, root=Path.cwd()))
        cases.append((identifier, product, brand, lang, json.dumps({"segments": list(map(asdict, draft))})))
    report = evals.score_baseline(cases, tmp_path / "baseline.json")
    assert all(case["shape_valid"] for case in report["cases"])
