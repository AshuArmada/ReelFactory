"""Replay synthetic provider responses through either writer, without network access."""
import json
from pathlib import Path

import pytest

from reelfactory import ad_prompt, evals, script
from test_evals import CASES, saved_case


REPORT = Path(__file__).with_name("baseline_report.json")


def replay(root):
    for index, case in enumerate(CASES):
        slug, product, brand, lang, clean = saved_case(case, root)
        template = script.build(product, brand, lang)
        yield "template/" + slug, product, brand, lang, json.dumps({"segments": list(map(vars, template))})
        for writer, frequency in (("ai", 7), ("local", 3), ("inception", 5)):
            if writer == "inception" and lang == "hi":
                continue
            rows = json.loads(clean)["segments"]
            if index % frequency == 0:
                rows[0]["overlay"] = "Save 37% on orders" if lang == "en" else "37% छूट देखिए"
            draft = json.dumps({"segments": rows})

            def model(prompt):
                if "FACT CORRECTION" in prompt:
                    return clean
                if (writer == "local" and index in (0, 4, 8, 12)
                        and "previous draft" not in prompt and "HINDI EDITOR" not in prompt):
                    return json.dumps({"segments": [dict(row, vo=row["vo"].split()[0]) for row in rows]})
                return draft

            result = ad_prompt.write_with_length_retry(
                product, brand, lang, ad_prompt.selling_points(product, lang), "", model)
            yield writer + "/" + slug, product, brand, lang, json.dumps({"segments": list(map(vars, result))})


def test_offline_baseline(monkeypatch, tmp_path):
    monkeypatch.setenv("REELFACTORY_SCRIPT_GRAPH", "0")
    assert evals.score_baseline(replay(tmp_path)) == json.loads(REPORT.read_text(encoding="utf-8"))


def test_graph_comparison(monkeypatch, tmp_path):
    pytest.importorskip("langchain_core")
    pytest.importorskip("langgraph.graph")
    monkeypatch.setenv("REELFACTORY_SCRIPT_GRAPH", "1")
    baseline = json.loads(REPORT.read_text(encoding="utf-8"))
    graph = evals.score_baseline(replay(tmp_path))
    assert sum(c["ungrounded_claims"] for c in baseline["cases"]) == 15
    for before, after in zip(baseline["cases"], graph["cases"], strict=True):
        assert after.pop("ungrounded_claims") == 0
        before.pop("ungrounded_claims")
        assert before == after
