"""WhatsApp-ready export: size math, encoder arguments, and how the flag
travels from the CLI, the build page and the queue down to render().

All fast: render()'s ffmpeg calls are captured, never run, and the
_render_variant tests stub voice/subtitles/render the way
test_security_fixes does.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from reelfactory import cli, render, templates
from reelfactory.config import Brand, Product
from reelfactory.render import (
    WHATSAPP_BUDGET_BYTES, WHATSAPP_MAX_BYTES, WHATSAPP_MAX_KBPS, WHATSAPP_MIN_KBPS,
    whatsapp_size, whatsapp_video_bitrate,
)
from reelfactory.script import Segment
from reelfactory.web.render_jobs import recipe_form, validate_preset

from test_encoding import build, captured, final_call, shot_calls, value_after  # noqa: F401
from test_render_jobs import reviewed


# ----------------------------------------------------------------- the math


def test_budget_constants():
    assert WHATSAPP_MAX_BYTES == 16 * 1024 * 1024
    assert render.WHATSAPP_WARN_SECONDS == 30.0
    assert WHATSAPP_BUDGET_BYTES < WHATSAPP_MAX_BYTES


@pytest.mark.parametrize("seconds", [20, 30, 45, 60, 120, 240])
def test_bitrate_keeps_video_plus_audio_inside_the_budget(seconds):
    kbps = whatsapp_video_bitrate(seconds)
    total_bytes = (kbps + render.WHATSAPP_AUDIO_KBPS) * 1000 / 8 * seconds
    assert WHATSAPP_MIN_KBPS <= kbps <= WHATSAPP_MAX_KBPS
    if kbps > WHATSAPP_MIN_KBPS:
        assert total_bytes <= WHATSAPP_BUDGET_BYTES


def test_bitrate_clamps_at_both_ends():
    assert whatsapp_video_bitrate(3) == WHATSAPP_MAX_KBPS        # short clip: no need to spend it all
    assert whatsapp_video_bitrate(0) == WHATSAPP_MAX_KBPS
    assert whatsapp_video_bitrate(3600) == WHATSAPP_MIN_KBPS     # quality floor
    assert whatsapp_video_bitrate(60) < whatsapp_video_bitrate(30)


@pytest.mark.parametrize("size,expected", [
    ((1080, 1920), (720, 1280)), ((1080, 1080), (720, 720)), ((1080, 1350), (720, 900)),
    ((1920, 1080), (1280, 720)), ((640, 360), (640, 360)), ((601, 999), (600, 998)),
])
def test_size_caps_short_side_at_720_and_stays_even(size, expected):
    w, h = whatsapp_size(*size)
    assert (w, h) == expected and w % 2 == 0 and h % 2 == 0


# ------------------------------------------------------- encoder arguments


def test_compose_args_when_whatsapp_safe(tmp_path, captured):
    calls = build(tmp_path, captured, preset="slow", whatsapp_safe=True)
    cmd = final_call(calls)
    assert int(value_after(cmd, "-crf")) >= 24                  # slow's own CRF is lower
    kbps = whatsapp_video_bitrate(3.5)                           # two 2s shots, 0.5s fade
    assert value_after(cmd, "-maxrate") == f"{kbps}k"
    assert value_after(cmd, "-bufsize") == f"{kbps}k"
    assert value_after(cmd, "-b:a") == "96k"
    # Pass one already works at the delivered size.
    shot = " ".join(shot_calls(calls)[0])
    assert "scale=720:1280" in shot and "1080:1920" not in shot


def test_compose_args_unchanged_by_default(tmp_path, captured):
    cmd = final_call(build(tmp_path, captured, preset="medium"))
    assert "-maxrate" not in cmd and value_after(cmd, "-b:a") == "160k"
    assert value_after(cmd, "-crf") == str(render.PRESET_CRF["medium"])


# --------------------------------------------- _render_variant + claims file


def _variant(project, monkeypatch, args, durations=(1.0,)):
    prod = Product.load(project / "products/test-rack")
    brand = Brand.load(project / "brand.yaml")
    seen = {}
    import reelfactory.pipeline.build as pipeline_build
    monkeypatch.setattr("reelfactory.pipeline.build.voice.synthesize",
                        lambda *a, **kw: [SimpleNamespace(duration=d, words=[]) for d in durations])
    monkeypatch.setattr("reelfactory.pipeline.build.voice.concat", lambda *a, **kw: project / "unused.wav")

    def subs(path, cues, timings, w, h, *a, **kw):
        seen["subs"] = (w, h)
        return project / "unused.ass"
    monkeypatch.setattr("reelfactory.pipeline.build.subtitles.write", subs)

    def fake_render(shots, ass, track, destination, size, *a, **kwargs):
        seen["size"], seen["whatsapp"] = size, kwargs.get("whatsapp_safe")
        destination.write_bytes(b"video")
    monkeypatch.setattr("reelfactory.pipeline.build.render", fake_render)
    segments = [Segment("hook", f"Line {i}", f"Line {i}") for i in range(len(durations))]
    written = pipeline_build._render_variant(prod, brand, "en", ["9:16"], project / "out", args,
                                             templates.load("classic"), segments, "_v2", writer="ai")
    return written, seen


def test_render_variant_passes_whatsapp_and_records_creative(project, monkeypatch):
    args = SimpleNamespace(tts="silent", no_music=True, preset="ultrafast", script="template",
                           whatsapp_safe=True, warnings=[])
    written, seen = _variant(project, monkeypatch, args)
    video = next(p for p in written if p.suffix == ".mp4")
    assert seen == {"subs": (720, 1280), "size": (720, 1280), "whatsapp": True}
    assert video.name.endswith("_wa.mp4")
    claims = json.loads(video.with_suffix(".claims.json").read_text(encoding="utf-8"))
    assert claims["runs"][0]["creative"] == {
        "template": "classic", "writer": "ai", "lang": "en", "aspect": "9:16",
        "variant_tag": "_v2", "whatsapp_safe": True}
    assert args.warnings == []


def test_long_video_warns_for_status(project, monkeypatch, capsys):
    args = SimpleNamespace(tts="silent", no_music=True, preset="ultrafast", script="template",
                           whatsapp_safe=True, warnings=[])
    _variant(project, monkeypatch, args, durations=(12.0, 12.0, 12.0))
    assert len(args.warnings) == 1 and "Status" in args.warnings[0]
    assert "warning:" in capsys.readouterr().out


def test_without_flag_nothing_changes(project, monkeypatch):
    args = SimpleNamespace(tts="silent", no_music=True, preset="ultrafast", script="template")
    written, seen = _variant(project, monkeypatch, args, durations=(40.0,))
    assert seen["size"] == (1080, 1920) and seen["whatsapp"] is False
    assert not any(p.name.endswith("_wa.mp4") for p in written)


# ------------------------------------------------------------- CLI + presets


def test_cli_flag_on_build_and_run(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(cli, "cmd_build", lambda args: seen.append(("build", args.whatsapp_safe)) or 0)
    monkeypatch.setattr(cli, "cmd_run", lambda args: seen.append(("run", args.whatsapp_safe)) or 0)
    monkeypatch.setitem(cli.DISPATCH, "build", cli.cmd_build)
    monkeypatch.setitem(cli.DISPATCH, "run", cli.cmd_run)
    assert cli.main(["build", str(tmp_path), "--whatsapp"]) == 0
    assert cli.main(["build", str(tmp_path)]) == 0
    assert cli.main(["run", "--whatsapp"]) == 0
    assert seen == [("build", True), ("build", False), ("run", True)]


PRESET = {"schema": 1, "name": "Old", "settings": {
    "tts": "silent", "preset": "ultrafast", "template": "", "voice_rate": "",
    "voice_delivery": "", "no_music": True, "lang": ["en"], "aspect": ["9:16"]}}


def test_presets_without_whatsapp_still_validate_and_with_it_must_be_bool():
    assert validate_preset(json.loads(json.dumps(PRESET)))["settings"].get("whatsapp_safe") is None
    with_flag = json.loads(json.dumps(PRESET))
    with_flag["settings"]["whatsapp_safe"] = True
    assert validate_preset(with_flag)["settings"]["whatsapp_safe"] is True
    with_flag["settings"]["whatsapp_safe"] = "yes"
    with pytest.raises(ValueError, match="WhatsApp"):
        validate_preset(with_flag)


# ------------------------------------------------------------------- web


def test_build_page_shows_checkbox_and_review_row(client):
    html = client.get("/products/test-rack/build").get_data(as_text=True)
    assert 'name="whatsapp_safe"' in html and 'data-review="whatsapp"' in html


def test_sync_build_passes_flag_to_build_one(client, monkeypatch):
    seen = []
    monkeypatch.setattr("reelfactory.pipeline.build.build_one", lambda *a, **k: seen.append(a[5].whatsapp_safe) or [])
    client.post("/products/test-rack/build", data=reviewed(whatsapp_safe="on"))
    client.post("/products/test-rack/build", data=reviewed())
    assert seen == [True, False]


def test_queue_records_flag_and_reopen_restores_it(client, app, monkeypatch):
    queue = app.extensions["render_queue"]
    monkeypatch.setattr(queue, "start", lambda: None)
    response = client.post("/products/test-rack/queue", data=reviewed(whatsapp_safe="on"))
    assert response.status_code == 200
    recipe = queue.recipe(queue.jobs()[0])
    assert recipe["settings"]["whatsapp_safe"] is True
    assert recipe["runs"][0]["writer"] == "template"
    assert recipe_form(recipe).get("whatsapp_safe") == "on"
    old = dict(recipe, settings={k: v for k, v in recipe["settings"].items() if k != "whatsapp_safe"})
    assert "whatsapp_safe" not in recipe_form(old)


def test_queue_worker_forwards_flag_and_recorded_writer(project, app, monkeypatch):
    queue = app.extensions["render_queue"]
    monkeypatch.setattr(queue, "start", lambda: None)
    from reelfactory.web.app import _render_args
    from dataclasses import asdict
    prod = Product.load(project / "products/test-rack")
    brand = Brand.load(project / "brand.yaml")
    args = _render_args(reviewed(whatsapp_safe="on"), brand)
    queue.enqueue(prod, brand, args, ["9:16"], [{"lang": "en", "writer": "ai", "photos": ["1.jpg"],
                  "segments": [asdict(Segment("hook", "Words", "Words"))]}])
    calls = []

    def fake_build(product, brand, lang, aspects, outroot, args, **kwargs):
        calls.append((args.whatsapp_safe, kwargs.get("writer")))
        return []
    monkeypatch.setattr("reelfactory.pipeline.build.build_one", fake_build)
    queue.drain()
    assert calls == [(True, "ai")]
    with pytest.raises(ValueError, match="writer"):
        queue.enqueue(prod, brand, args, ["9:16"], [{"lang": "en", "writer": "http://x", "photos": ["1.jpg"],
                      "segments": [asdict(Segment("hook", "Words", "Words"))]}])
