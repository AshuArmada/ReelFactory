"""Provider contracts use the real retry loops with an offline HTTP boundary."""
import json

import pytest
import requests

from reelfactory import gemini, hosted_script, llm, local_llm, telemetry
from reelfactory.config import Brand, Product
from reelfactory.pipeline.options import WriterOptions
from reelfactory.scripting import service


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    for key in ("GEMINI_API_KEY", "GEMINI_API_KEY_BACKUP", "LOCAL_LLM_API_KEY", "LOCAL_LLM_BASE_URL",
                "INCEPTION_API_KEY", "INCEPTION_BASE_URL", "INCEPTION_MODEL"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(
        "gemini_key=gemini-private\nLOCAL_LLM_API_KEY=local-private\n"
        "LOCAL_LLM_BASE_URL=http://localhost:8181/v1\n"
        "INCEPTION_API_KEY=inception-private\nINCEPTION_BASE_URL=https://private.example/v2\n"
        "INCEPTION_MODEL=workspace-model\n", encoding="utf-8")
    return tmp_path


def response(code, data):
    result = requests.Response()
    result.status_code = code
    result._content = json.dumps(data).encode()
    return result


def client_for(provider, root) -> llm.LLMClient:
    if provider == "gemini":
        return gemini.GeminiClient("workspace-model", root=root)
    if provider == "local":
        return local_llm.LocalLLMClient("workspace-model", root=root)
    return hosted_script.InceptionClient(root=root)


@pytest.mark.parametrize("provider", ["gemini", "local", "inception"])
@pytest.mark.parametrize("reported", [True, False])
def test_result_usage_retry_latency_and_workspace(provider, reported, workspace, monkeypatch):
    client = client_for(provider, workspace)
    prompt, content = "private input words", "private output words"
    if provider == "gemini":
        data = {"candidates": [{"content": {"parts": [{"text": content}]}, "finishReason": "STOP"}]}
        if reported:
            data["usageMetadata"] = {"promptTokenCount": 17, "candidatesTokenCount": 8, "thoughtsTokenCount": 0}
    else:
        data = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
        if reported:
            data["usage"] = {"prompt_tokens": 17, "completion_tokens": 8,
                             "completion_tokens_details": {"reasoning_tokens": 0}}
    calls, sleeps, events = [], [], []
    replies = iter([response(503, {}), response(200, data)])
    def post(url, **kwargs):
        calls.append((url, kwargs))
        return next(replies)
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(gemini.time, "sleep", sleeps.append)
    monkeypatch.setattr(gemini.time, "monotonic", lambda: 11.25 if sleeps else 10.0)
    token = telemetry.sink.set(lambda label, details: events.append((label, details)))
    try:
        images = (llm.ImagePart("image/jpeg", b"private image"),) if client.capabilities.vision else ()
        result = client.complete(llm.LLMRequest(prompt, temperature=0.4, images=images))
    finally:
        telemetry.sink.reset(token)
    usage = llm.Usage(17, 8, 0) if reported else llm.Usage()
    reason = "STOP" if provider == "gemini" else "stop"
    assert result == llm.LLMResult(content, provider, "workspace-model", usage, 1250, reason)
    assert len(sleeps) == 1 and len(calls) == 2 and calls[0] == calls[1]
    url, kwargs = calls[0]
    if provider == "gemini":
        assert kwargs["headers"]["x-goog-api-key"] == "gemini-private"
        assert kwargs["json"]["generationConfig"]["temperature"] == 0.4
        assert kwargs["json"]["contents"][0]["parts"][1]["inlineData"]["mimeType"] == "image/jpeg"
    else:
        base = "http://localhost:8181/v1" if provider == "local" else "https://private.example/v2"
        assert url == base + "/chat/completions"
        assert kwargs["headers"]["Authorization"] == f"Bearer {provider}-private"
        assert kwargs["json"]["temperature"] == 0.4
    if provider == "inception":
        assert kwargs["allow_redirects"] is False
    assert [details for label, details in events if label == "LLM completion"] == [
        dict(provider=provider, model="workspace-model", **vars(usage), latency_ms=1250, finish_reason=reason)]
    for sensitive in (prompt, content, url, f"{provider}-private"):
        assert sensitive not in str(events)


@pytest.mark.parametrize("provider,error_type", [
    ("gemini", gemini.GeminiQuotaError), ("local", local_llm.LocalLLMError),
    ("inception", hosted_script.HostedScriptError),
])
def test_client_propagates_hard_failure_without_retry(provider, error_type, workspace, monkeypatch):
    calls = []
    def post(*args, **kwargs):
        calls.append(1)
        return response(429, {"error": {"message": "Daily quota exceeded"}})
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(gemini.time, "sleep", lambda _: pytest.fail("hard quota should not wait"))
    with pytest.raises(error_type, match="429"):
        client_for(provider, workspace).complete(llm.LLMRequest("private"))
    assert calls == [1]


def test_script_service_passes_explicit_root_to_provider(workspace, monkeypatch):
    product = Product(slug="rack", dir=workspace, photos=[], name_en="Rack", name_hi="Rack", usp_en=["Blue"])
    def post(url, **kwargs):
        assert url == "https://private.example/v2/chat/completions"
        assert kwargs["headers"]["Authorization"] == "Bearer inception-private"
        return response(401, {})
    monkeypatch.setattr(requests, "post", post)
    with pytest.raises(hosted_script.HostedScriptError, match="HTTP 401"):
        service.build_segments(product, Brand(), "en", WriterOptions(script="inception"), root=workspace)


def test_debug_exports_allow_only_completion_metadata(client, app, workspace, monkeypatch):
    sensitive = ["the private prompt", "the private response", "https://private.example/v2",
                 "local-private", "9000012345", str(workspace)]
    model = str(workspace / "9000012345.gguf")
    body = {"choices": [{"message": {"content": sensitive[1]}, "finish_reason": sensitive[2]}],
            "usage": {"completion_tokens": 0, "completion_tokens_details": {"reasoning_tokens": sensitive[3]}}}
    monkeypatch.setattr(requests, "post", lambda *a, **k: response(200, body))
    @app.post("/test/llm")
    def generate():
        local_llm.LocalLLMClient(model, root=workspace).complete(llm.LLMRequest(sensitive[0]))
        return "ok"
    assert client.post("/test/llm").status_code == 200
    for path in ("/debug/data", "/debug/download"):
        export = client.get(path).json
        events = export["runs"][0]["events"]
        details, = [e["details"] for e in events if e["label"] == "LLM completion"]
        assert details["model"] == details["finish_reason"] == "unknown"
        assert details["input_tokens"] is details["reasoning_tokens"] is None
        assert details["output_tokens"] == 0 and details["latency_ms"] >= 0
        for value in sensitive:
            assert value not in str(export)
