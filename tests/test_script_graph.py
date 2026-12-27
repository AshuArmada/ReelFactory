"""No live provider calls or tracing. Optional libraries need not be installed."""
import json
import os
import subprocess
import sys
from unittest.mock import Mock

import pytest

from reelfactory import ad_prompt, evals, llm
from test_script_recovery import brief


@pytest.fixture
def graph(monkeypatch):
    pytest.importorskip("langchain_core")
    pytest.importorskip("langgraph")
    from reelfactory import script_graph
    monkeypatch.setenv("REELFACTORY_SCRIPT_GRAPH", "1")
    return script_graph


def raw(rows):
    return json.dumps({"segments": rows})


def write(product, brand, model, lang="en"):
    return ad_prompt.write_with_length_retry(product, brand, lang, product.usps(lang), "", model)


@pytest.mark.parametrize("missing", ["langgraph", "langchain_core"])
def test_missing_optional_dependency(monkeypatch, tmp_path, missing):
    monkeypatch.setenv("REELFACTORY_SCRIPT_GRAPH", "1")
    for name in list(sys.modules):
        if name.startswith(missing + ".") or name in ("reelfactory.script_graph", "reelfactory.langchain_adapter"):
            monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, missing, None)
    product, brand, rows = brief(tmp_path)
    rows[0]["overlay"] = "Save 37%"
    model = Mock(return_value=raw(rows))
    assert write(product, brand, model)[0].overlay == "Save 37%"
    model.assert_called_once()


@pytest.mark.parametrize("lang", ["en", "hi"])
def test_pinned_text_is_never_rewritten(graph, tmp_path, lang):
    product, brand, _ = brief(tmp_path)
    setattr(product, "script_" + lang, ["Save 37%"])
    setattr(product, "overlay_" + lang, ["Pinned caption"])
    model = Mock()
    result = write(product, brand, model, lang)
    model.assert_not_called()
    assert result[0].vo == "Save 37%"
    assert evals.ungrounded_claims(product, brand, result, lang) == 1


@pytest.mark.parametrize("failure", ["network", "invalid", "unflagged", "rule", "equal", "partial"])
def test_advisory_correction(graph, tmp_path, failure):
    product, brand, rows = brief(tmp_path)
    product.avoid = ["forbidden"]
    rows[0]["overlay"] = "Save 37%"
    rows[1]["overlay"] = "Only ₹870"
    revised = [dict(row) for row in rows]
    revised[0]["overlay"] = "Blue chair"
    if failure == "unflagged":
        revised[-1]["vo"] = "Unrelated change"
    elif failure == "rule":
        revised[0]["vo"] = "Forbidden"
    elif failure == "equal":
        revised[0]["overlay"] = "Now 93% off"
    correction = {"network": TimeoutError(), "invalid": "{}"}.get(failure, raw(revised))
    model = Mock(side_effect=[raw(rows), correction])
    result = write(product, brand, model)
    assert model.call_count == 2
    assert "FACT CORRECTION" in model.call_args.args[0]
    assert list(map(vars, result)) == (revised if failure == "partial" else rows)
    assert evals.ungrounded_claims(product, brand, result, "en") == (1 if failure == "partial" else 2)


@pytest.mark.parametrize("invalid", [True, False])
def test_six_call_hindi_revalidates_fact_edit(graph, tmp_path, invalid):
    product, brand, rows = brief(tmp_path)
    rows = [dict(row, vo="अपने घर के लिए सही कुर्सी चुनिए।", overlay="नीली कुर्सी") for row in rows]
    rows[0]["overlay"] = "37% छूट"
    short = [dict(row, vo="देखिए") for row in rows]
    revised = [dict(row) for row in rows]
    revised[0]["overlay"] = "नीली कुर्सी"
    if invalid:
        revised[0]["vo"] = ""
    model = Mock(side_effect=["{}", raw(short), raw(rows), "{}", raw(rows), raw(revised)])
    result = write(product, brand, model, "hi")
    assert model.call_count == graph.MAX_CALLS == 6
    assert "FACT CORRECTION" in model.call_args.args[0]
    assert list(map(vars, result)) == (rows if invalid else revised)


@pytest.mark.parametrize("budget", ["calls", "deadline"])
@pytest.mark.parametrize("lang", ["hi", "en"])
def test_budget_exhaustion(graph, monkeypatch, tmp_path, budget, lang):
    product, brand, rows = brief(tmp_path)
    rows[0]["overlay"] = "Save 37%"
    now = 0
    monkeypatch.setattr(graph, "monotonic", lambda: now)
    if budget == "calls":
        monkeypatch.setattr(graph, "MAX_CALLS", 1)

    def generate(prompt):
        nonlocal now
        if budget == "deadline":
            now += graph.DEADLINE_SECONDS
        return raw(rows)

    model = Mock(side_effect=generate)
    if lang == "hi":
        with pytest.raises(ValueError, match="budget"):
            write(product, brand, model, lang)
    else:
        assert list(map(vars, write(product, brand, model))) == rows
    model.assert_called_once()


def test_chat_adapter_usage_and_errors():
    pytest.importorskip("langchain_core")
    from reelfactory.langchain_adapter import ReelChatModel
    client = Mock()
    client.complete.side_effect = [
        llm.LLMResult("ok", "local", "fake", llm.Usage(10, 8, 3), 7, "stop"),
        ConnectionError("offline"),
    ]
    chat = ReelChatModel(client=client)
    message = chat.invoke("brief", schema={"type": "object"}, temperature=0.5)
    client.complete.assert_called_once_with(llm.LLMRequest("brief", {"type": "object"}, 0.5))
    assert message.content == "ok"
    assert message.response_metadata["finish_reason"] == "stop"
    assert message.usage_metadata == {"input_tokens": 10, "output_tokens": 8, "total_tokens": 18,
                                      "output_token_details": {"reasoning": 3}}
    with pytest.raises(ConnectionError, match="offline"):
        chat.invoke("brief")
    assert client.complete.call_count == 2


def test_tracing_disabled_before_import():
    pytest.importorskip("langchain_core")
    env = dict(os.environ, LANGCHAIN_TRACING_V2="true", LANGSMITH_TRACING="true")
    subprocess.run([sys.executable, "-c", """
import os
from reelfactory.langchain_adapter import ReelChatModel
from langsmith.utils import tracing_is_enabled
assert os.environ['LANGCHAIN_TRACING_V2'] == os.environ['LANGSMITH_TRACING'] == 'false'
assert not tracing_is_enabled()
"""], env=env, check=True)
