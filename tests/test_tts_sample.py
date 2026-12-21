"""Voice audition: one line through the real backend switch, cached, never billed twice."""
from pathlib import Path

import pytest
from flask.testing import FlaskClient

from reelfactory import voice
from reelfactory.voice import Clip, TTSError
from conftest import read_yaml, write_yaml


@pytest.fixture
def fake_tts(monkeypatch):
    """Replace the backend switch; records each call and writes a tiny file."""
    calls = []

    def synthesize(lines, lang, voice_name, rate, outdir, backend="edge", **options):
        calls.append(dict(lines=lines, lang=lang, voice=voice_name, rate=rate, backend=backend, **options))
        outdir.mkdir(parents=True, exist_ok=True)
        suffix = ".wav" if backend in ("gemini", "silent") else ".mp3"
        path = outdir / f"seg00{suffix}"
        path.write_bytes(b"AUDIO:" + lines[0].encode("utf-8"))
        return [Clip(path, 2.0)]

    monkeypatch.setattr(voice, "synthesize", synthesize)
    return calls


def sample(client, **fields):
    data = dict(text="Holds 150 kilos per shelf.", lang="en", tts="edge", voice_rate="", voice_delivery="")
    data.update(fields)
    return client.post("/products/test-rack/tts-sample", json=data)


def test_synthesize_line_uses_the_shared_backends(fake_tts, tmp_path):
    clip = voice.synthesize_line("  Hello there  ", "en", "en-IN-PrabhatNeural", "+6%", tmp_path,
                                 "gemini", gemini_voice="Kore", delivery="Calm")
    assert clip.path.suffix == ".wav" and clip.path.exists()
    assert fake_tts == [dict(lines=["Hello there"], lang="en", voice="en-IN-PrabhatNeural", rate="+6%",
                             backend="gemini", gemini_voice="Kore", delivery="Calm")]
    assert voice.MEDIA_TYPES[clip.path.suffix] == "audio/wav"


def test_synthesize_line_rejects_an_empty_line(fake_tts, tmp_path):
    with pytest.raises(TTSError):
        voice.synthesize_line("   ", "en", "v", "+0%", tmp_path)
    assert not fake_tts


def test_sample_streams_audio_without_caching_headers(client, fake_tts):
    response = sample(client)
    assert response.status_code == 200
    assert response.mimetype == "audio/mpeg"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.data == b"AUDIO:Holds 150 kilos per shelf."
    call = fake_tts[0]
    # Brand defaults fill whatever the page left blank.
    assert call["voice"] == "en-IN-PrabhatNeural" and call["rate"] == "+6%"
    assert call["delivery"] == voice.DEFAULT_DELIVERY


def test_wav_backends_report_wav(client, fake_tts):
    response = sample(client, tts="gemini", voice_delivery="Slow and warm")
    assert response.status_code == 200
    assert response.mimetype == "audio/wav"
    assert fake_tts[0]["delivery"] == "Slow and warm"


def test_identical_requests_hit_the_cache(client, fake_tts, project):
    assert sample(client).status_code == 200
    assert sample(client).status_code == 200
    assert len(fake_tts) == 1, "a repeated Listen must not bill the voice again"
    assert sample(client, text="A different line.").status_code == 200
    assert sample(client, voice_rate="-10%").status_code == 200
    assert len(fake_tts) == 3
    cached = list((project / ".tts-sample-cache").glob("*.mp3"))
    assert len(cached) == 3
    assert not list((project / ".tts-sample-cache").glob(".sample-*")), "temp folders are cleaned up"


def test_changing_the_brand_voice_is_a_cache_miss(client, fake_tts, project):
    assert sample(client).status_code == 200
    brand = read_yaml(project / "brand.yaml")
    brand["voice_en"] = "en-IN-NeerjaNeural"
    write_yaml(project / "brand.yaml", brand)
    assert sample(client).status_code == 200
    assert [c["voice"] for c in fake_tts] == ["en-IN-PrabhatNeural", "en-IN-NeerjaNeural"]


def test_form_fields_work_too(client, fake_tts):
    response = client.post("/products/test-rack/tts-sample",
                           data=dict(text="नमस्ते", lang="hi", tts="edge", voice_rate="+0%"))
    assert response.status_code == 200
    assert fake_tts[0]["lang"] == "hi" and fake_tts[0]["rate"] == "+0%"


@pytest.mark.parametrize("fields, message", [
    (dict(text=""), "1 to 600"),
    (dict(text="x" * 601), "1 to 600"),
    (dict(lang="fr"), "valid language"),
    (dict(tts="evil"), "valid voice"),
    (dict(voice_rate="+90%"), "speaking pace"),
    (dict(voice_delivery="x" * 1501), "1500"),
])
def test_invalid_input_is_rejected_before_any_synthesis(client, fake_tts, fields, message):
    response = sample(client, **fields)
    assert response.status_code == 400
    assert message in response.get_json()["error"]
    assert not fake_tts


@pytest.mark.parametrize("slug", ["no-such-product", "Test-Rack", "..%2Fproducts"])
def test_unknown_or_noncanonical_products_are_not_found(client, fake_tts, slug):
    response = client.post(f"/products/{slug}/tts-sample", json=dict(text="Hi", lang="en", tts="edge"))
    assert response.status_code == 404
    assert not fake_tts


def test_provider_failure_is_a_clear_502(client, monkeypatch, project):
    def broken(*args, **kwargs):
        raise TTSError("ElevenLabs rejected the key.")
    monkeypatch.setattr(voice, "synthesize", broken)
    response = sample(client, tts="elevenlabs")
    assert response.status_code == 502
    assert response.get_json() == {"ok": False, "error": "ElevenLabs rejected the key."}
    assert not list((project / ".tts-sample-cache").glob("*.mp3")), "a failure is never cached"


def test_sample_requires_the_workspace_token(app, fake_tts):
    raw = FlaskClient(app, use_cookies=True)
    response = raw.post("/products/test-rack/tts-sample", json=dict(text="Hi", lang="en", tts="edge"))
    assert response.status_code == 403
    assert not fake_tts


def test_build_page_offers_listen_only_with_javascript(client, fake_tts):
    from conftest import form
    html = client.post("/products/test-rack/script", data=form(lang="en", script="template")).get_data(as_text=True)
    assert "data-listen-scene hidden" in html
    assert 'data-tts-sample-url="/products/test-rack/tts-sample"' in html
