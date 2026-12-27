import asyncio
import json
import sys
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from reelfactory import ai_video, langfuse_sink, llm, local_llm, photo_analysis, telemetry
from reelfactory.config import Brand, Product
from reelfactory.pipeline import build
from reelfactory.pipeline.options import RenderOptions
from reelfactory.redaction import configured_secrets, redact
from reelfactory.script import Segment
from reelfactory.scripting.service import ScriptDraft


def broken(*_):
    raise ValueError("observer failed")


def test_observers_are_hierarchical_and_task_local():
    legacy = []
    collected = []

    async def work(name):
        private = []
        with telemetry.observe(lambda *record: private.append(record)):
            with telemetry.trace("script.write", language=name) as trace:
                await asyncio.sleep(0)
                with telemetry.generation("draft", provider="local", model="qwen2.5") as gen:
                    telemetry.event("Local model attempt", attempt=1)
                    telemetry.event("Local model attempt", attempt=2)
                    gen.usage(output_tokens=7)
                    telemetry.score("hard_rules", True, comment="local comment", id="custom-id")
                assert telemetry.current_trace_id() == trace.trace_id
        return trace, private

    async def run():
        return await asyncio.gather(work("en"), work("hi"))

    token = telemetry.sink.set(lambda label, data: legacy.append((label, data)))
    try:
        with telemetry.observe(broken), telemetry.observe(lambda *row: collected.append(row)):
            results = asyncio.run(run())
    finally:
        telemetry.sink.reset(token)
    assert len(legacy) == 4
    assert all(set(data) == {"attempt"} for _, data in legacy)
    assert results[0][0].trace_id != results[1][0].trace_id
    for trace, private in results:
        assert {detail["trace_id"] for _, _, detail in private} == {trace.trace_id}
        start, = [data for phase, name, data in private if (phase, name) == ("start", "draft")]
        end, = [data for phase, name, data in private if (phase, name) == ("end", "draft")]
        score, = [data for phase, _, data in private if phase == "score"]
        assert trace.span_id == start["parent_span_id"]
        assert end["span_id"] == start["span_id"] == score["span_id"]
        assert (end["attempts"], end["output_tokens"], score["id"]) == (2, 7, "custom-id")
    assert len(collected) == sum(len(private) for _, private in results)
    assert telemetry.current_trace_id() is None


def test_debug_and_legacy_sink_survive_a_bad_observer(client, app):
    received = []

    @app.post("/test/telemetry")
    def action():
        with telemetry.trace("script.write"), telemetry.stage("Local test step"):
            telemetry.event("Script validation", words=12)
        return "ok"

    with telemetry.observe(broken), telemetry.observe(lambda *record: received.append(record)):
        response = client.post("/test/telemetry")
    assert response.status_code == 200
    run = client.get("/debug/data").json["runs"][0]
    assert any(event["label"] == "Script validation" for event in run["events"])
    assert any(phase == "end" and name == "script.write" for phase, name, _ in received)
    with telemetry.observe(lambda *record: received.append(record)):
        received.clear()
        response = client.post("/products/test-rack/fact-check", data={"lang": "en"})
    assert response.status_code == 200
    assert received == []
    assert client.get("/debug/data").json["runs"][0] == run


class RecordedClient:
    def __init__(self):
        self.exports = []
        self.observations = 0

    def start(self, **data):
        self.exports.append(("start", data))
        self.observations += 1
        return SimpleNamespace(id=f"{self.observations:016x}",
                               update=lambda **details: self.exports.append(("end", details)),
                               end=lambda: None)

    def create_score(self, **data):
        self.exports.append(("score", data))


@pytest.fixture
def configured(tmp_path, monkeypatch):
    for name in ("REELFACTORY_LANGFUSE", "REELFACTORY_LANGFUSE_CONTENT", "REELFACTORY_LANGFUSE_GROWTH",
                 "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text(
        "LANGFUSE_PUBLIC_KEY=private-public-credential\n"
        "LANGFUSE_SECRET_KEY=private-secret-credential\n"
        "LANGFUSE_BASE_URL=https://trace.example.test\n"
        "GEMINI_API_KEY=provider-secret-credential\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(langfuse_sink, "_clients", {})
    monkeypatch.setattr(langfuse_sink, "_observers", {})
    return tmp_path


def test_keys_and_content_flag_alone_cannot_enable_export(configured, monkeypatch):
    constructor = Mock(side_effect=AssertionError("SDK must not load"))
    monkeypatch.setattr(langfuse_sink, "_make_client", constructor)
    monkeypatch.setenv("REELFACTORY_LANGFUSE_CONTENT", "1")
    with telemetry.workspace(configured), telemetry.trace("script.write"):
        telemetry.score("render_success", True)
    constructor.assert_not_called()


def test_missing_sdk_is_nonfatal(configured, monkeypatch):
    monkeypatch.setenv("REELFACTORY_LANGFUSE", "1")
    monkeypatch.setitem(sys.modules, "langfuse", None)
    with telemetry.workspace(configured), telemetry.trace("script.write"):
        assert langfuse_sink.observer_for(configured) is None
        telemetry.event("Script validation", words=20)
    langfuse_sink.flush()


@pytest.mark.parametrize("content", [False, True])
def test_exports_are_allowlisted_and_redacted(configured, monkeypatch, content):
    client = RecordedClient()
    constructor = Mock(return_value=(client, client.start))
    monkeypatch.setattr(langfuse_sink, "_make_client", constructor)
    monkeypatch.setenv("REELFACTORY_LANGFUSE", "1")
    if content:
        monkeypatch.setenv("REELFACTORY_LANGFUSE_CONTENT", "1")
    private = ["provider-secret-credential", "private-secret-credential", "private-public-credential",
               "https://api.provider.test/project", r"C:\private\product.png", "9000012345",
               "24 Fictional Road", "data:image/png;base64,AABBCCDD==", "private_postiz_account"]
    prompt = "Private prompt sentence\n" + "\n".join(private[:-1]) + "\nPostiz account ID: " + private[-1]
    with telemetry.workspace(configured), telemetry.trace("script.write", product_slug="private-catalog-slug",
                                                          writer="ai", path=private[4]) as trace:
        with telemetry.generation("draft", provider="gemini", model="gemini-2.5-flash", prompt_revision=1) as gen:
            gen.usage(input_tokens=11, output_tokens=4, provider_url=private[3], image=private[7], audio=b"raw")
            gen.content(prompt=prompt, script="Private script sentence")
        telemetry.score("length_ratio", 1.0, comment=prompt)
    constructor.assert_called_once_with("private-public-credential", "private-secret-credential",
                                        "https://trace.example.test")
    encoded = json.dumps(client.exports)
    for value in (*private, "private-catalog-slug", "provider_url", "audio", str(configured)):
        assert json.dumps(value)[1:-1] not in encoded
    assert ("Private prompt sentence" in encoded) is content
    assert ("Private script sentence" in encoded) is content
    assert ("[REDACTED]" in encoded) is content
    assert '"usage_details": {"input": 11, "output": 4}' in encoded
    assert {"trace_id": trace.trace_id, "parent_span_id": "0000000000000001"} == client.exports[1][1]["trace_context"]
    first_hash = client.exports[4][1]["metadata"]["product_hash"]
    other = configured / "other"
    other.mkdir()
    (other / ".env").write_bytes((configured / ".env").read_bytes())
    with telemetry.workspace(other), telemetry.trace("script.write", product_slug="private-catalog-slug"):
        pass
    second_hash = client.exports[-1][1]["metadata"]["product_hash"]
    assert len(first_hash) == len(second_hash) == 64
    assert first_hash != second_hash


def test_generation_covers_provider_retries_once(monkeypatch):
    reply = Mock(status_code=200)
    reply.json.return_value = {
        "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1},
    }
    monkeypatch.setattr(local_llm.requests, "post", Mock(side_effect=[
        local_llm.requests.ConnectionError(), reply,
    ]))
    monkeypatch.setattr(local_llm.time, "sleep", lambda *_: None)
    records = []
    with telemetry.observe(lambda *record: records.append(record)):
        result = local_llm.LocalLLMClient("qwen2.5").complete(llm.LLMRequest("sensitive draft"))
    assert result.text == "OK"
    detail, = [data for phase, _, data in records if phase == "end" and data["kind"] == "generation"]
    assert (detail["attempts"], detail["input_tokens"], detail["finish_reason"]) == (2, 3, "stop")
    assert "sensitive draft" not in str(records)


def test_clip_transport_preserves_uncertain_without_status_polling_noise(monkeypatch):
    monkeypatch.setattr(ai_video, "_call", Mock(side_effect=[
        ai_video.VideoError("lost", uncertain=True), {"id": "task", "status": "pending"},
    ]))
    records = []
    with telemetry.observe(lambda *record: records.append(record)):
        with pytest.raises(ai_video.VideoError) as exc:
            ai_video.create({"model_id": "veo-3.1-generate-001", "duration_secs": 6,
                             "prompt": "private clip prompt", "start_frame": "private image"}, "private key")
        assert exc.value.uncertain
        ai_video.status("task", "private key")
    completed, = [data for phase, name, data in records if (phase, name) == ("end", "clip.create")]
    assert completed["state"] == "uncertain"
    assert completed["duration_secs"] == 6
    assert "private" not in str(records)


def test_photo_generations_record_counts_and_usage_only(tmp_path, monkeypatch):
    image = tmp_path / "private-image-name.png"
    image.write_bytes(b"image-bytes-from-a-fixture")
    product = Product("fixture", tmp_path, "Product", "Product", [image])
    monkeypatch.setattr(photo_analysis.gemini, "resolve_key", lambda _: "private-photo-key")
    monkeypatch.setattr(photo_analysis.gemini, "resolve_backup_key", lambda: None)

    def response(value):
        return {"candidates": [{"content": {"parts": [{"text": json.dumps(value)}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 23}}

    monkeypatch.setattr(photo_analysis.gemini, "generate_content", Mock(side_effect=[
        response({"photos": [{"name": image.name, "summary": "private photo description"}]}),
        response({"group_summary": "private group summary"}),
    ]))
    records = []
    with telemetry.observe(lambda *row: records.append(row)):
        photo_analysis.analyze(product, Brand())
    generations = {name: data for phase, name, data in records
                   if phase == "end" and data["kind"] == "generation"}
    batch, combine = generations["describe_batch"], generations["combine"]
    assert batch["photos"] == combine["photos"] == 1
    assert batch["bytes"] == image.stat().st_size
    assert batch["input_tokens"] == combine["input_tokens"] == 23
    assert batch["prompt_revision"] == photo_analysis.ANALYSIS_REVISION
    assert "private" not in str(records)


def test_render_trace_links_draft_and_writes_claims_sidecar(project, monkeypatch):
    product = Product.load(project / "products/test-rack")
    brand = Brand.load(project / "brand.yaml")
    monkeypatch.setattr(build, "probe_photos", lambda *_: {})
    monkeypatch.setattr(build.voice, "synthesize", lambda *_, **__: [SimpleNamespace(duration=0.5, words=[])])
    monkeypatch.setattr(build.voice, "concat", lambda *_, **__: project / "voice.wav")
    monkeypatch.setattr(build.subtitles, "write", lambda *_, **__: project / "captions.ass")
    monkeypatch.setattr(build, "render", lambda a, b, c, dest, *_, **__: dest.write_bytes(b"fake.mp4"))
    draft = ScriptDraft([Segment("hook", "Synthetic narration", "Synthetic overlay")], "ab" * 16)
    args = RenderOptions(tts="silent", whatsapp_safe=True, no_music=True)
    records = []
    with telemetry.observe(lambda *row: records.append(row)):
        paths = build.build_one(product, brand, "en", ["9:16"], project / "out", args, segments=draft)
    video, = [path for path in paths if path.suffix == ".mp4"]
    manifest = json.loads(video.with_suffix(".claims.json").read_text(encoding="utf-8"))
    render, = [data for phase, name, data in records if (phase, name) == ("end", "reel.render")]
    narration, = [data for phase, name, data in records if (phase, name) == ("end", "narration")]
    assert manifest["trace_id"] == render["trace_id"] == narration["trace_id"]
    assert render["script_trace_id"] == draft.trace_id
    assert narration["characters"] == len(draft[0].vo)
    assert narration["speech_seconds"] == 0.5
    assert {name: data["value"] for phase, name, data in records if phase == "score"} == {
        "render_success": True, "whatsapp_size_ok": True,
    }
    assert draft[0].vo not in str(records)


def test_flush_has_a_deadline(monkeypatch):
    release = Event()
    client = SimpleNamespace(flush=release.wait)
    monkeypatch.setattr(langfuse_sink, "_clients", {"public": ("secret", "url", client, None)})
    started = monotonic()
    try:
        langfuse_sink.flush(timeout=0.02)
        assert monotonic() - started < 0.5
    finally:
        release.set()


def test_shared_redactor():
    assert redact("token123 https://api.test/clip +91 90000 12345 C:\\workspace\\input.mp4",
                  ("token123",)) == "[REDACTED] [REDACTED] [REDACTED] [REDACTED]"


@pytest.mark.parametrize("value", ["1", "ok", "499", " 1 "])
def test_short_secret_values_do_not_corrupt_text(monkeypatch, tmp_path, value):
    from reelfactory.workflows.script_runs import _checkpoint_text
    monkeypatch.setenv("SHORT_TEST_KEY", value)
    monkeypatch.setenv("REAL_TEST_KEY", "abcd")
    secrets = configured_secrets(tmp_path / ".env")
    assert value not in secrets and "abcd" in secrets
    text = "Rs 1,499 looks ok"
    assert redact(text, secrets) == _checkpoint_text(text, secrets) == text
    assert redact(text, (value,)) == text
    assert redact("key abcd", secrets) == "key [REDACTED]"
