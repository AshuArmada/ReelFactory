"""Regression tests for Phase 0 fixes: desktop JS, provider tests, batch queue, offline growth accounts."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import shutil
import subprocess
from types import SimpleNamespace
import urllib.request

from conftest import BRAND, PRODUCT, make_product
from reelfactory import desktop
from reelfactory.growth import Store


def test_desktop_external_link_js_has_valid_syntax(tmp_path):
    assert "https:')) {" not in desktop._EXTERNAL_LINK_JS
    node = shutil.which("node")
    if node:
        js_file = tmp_path / "ext.js"
        js_file.write_text(desktop._EXTERNAL_LINK_JS, encoding="utf-8")
        proc = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr


def test_api_test_connection_honors_custom_urls_aliases_and_ollama_v1(client, app, project, monkeypatch):
    env_path = project / ".env"
    env_path.write_text(
        "POSTIZ_BASE_URL=https://postiz.example.internal/api\n"
        "POSTIZ_API_KEY=pk_test_1234\n"
        "INCEPTION_BASE_URL=https://inception.example.internal/v2\n"
        "INCEPTION_API_KEY=inc_test_1234\n"
        "gemini_key=gem_alias_1234\n",
        encoding="utf-8",
    )
    app.config["API_ENV_PATH"] = env_path
    seen_urls = []

    class FakeResponse:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def fake_urlopen(req, timeout=5):
        seen_urls.append(req.full_url)
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    assert client.post("/settings/apis/test", json={"provider": "postiz"}).json["ok"] is True
    assert client.post("/settings/apis/test", json={"provider": "inception"}).json["ok"] is True
    assert client.post("/settings/apis/test", json={"provider": "gemini"}).json["ok"] is True
    assert client.post("/settings/apis/test", json={"provider": "local"}).json["ok"] is True

    assert seen_urls == [
        "https://postiz.example.internal/api/integrations",
        "https://inception.example.internal/v2/models",
        "https://generativelanguage.googleapis.com/v1beta/models?key=gem_alias_1234",
        "http://localhost:11434/api/tags",
    ]


def test_batch_queue_cycles_default_photos_excludes_ai_clips_and_keeps_writer(client, app, project, photos, monkeypatch):
    prod_dir = make_product(project, "two-pics", PRODUCT, photos, n_photos=2)
    clip_name = "ai-" + "a" * 32 + ".mp4"
    (prod_dir / "photos" / clip_name).write_bytes(b"clip")

    called_writers = []
    from reelfactory.script import Segment
    def fake_build_segments(prod, brand, lang, args=None, variant=0):
        called_writers.append(args.script)
        return [Segment("hook", f"Line {i}", f"Cap {i}") for i in range(5)]

    monkeypatch.setattr("reelfactory.scripting.service.build_segments", fake_build_segments)
    captured = []
    queue = app.extensions["render_queue"]
    monkeypatch.setattr(queue, "enqueue", lambda prod, brand, args, aspects, runs: captured.append(runs))
    monkeypatch.setattr(queue, "start", lambda: None)

    resp = client.post("/products/batch-queue", json={"slugs": ["two-pics"], "langs": ["en"], "writer": "ai"})
    assert resp.status_code == 200
    assert resp.json == {"ok": True, "queued": ["two-pics"], "errors": []}
    assert called_writers == ["ai"]
    run = captured[0][0]
    assert run["writer"] == "ai"
    assert run["photos"] == ["1.jpg", "2.jpg", "1.jpg", "2.jpg", "1.jpg"]
    assert clip_name not in run["photos"]

    bad = client.post("/products/batch-queue", json={"slugs": ["two-pics"], "langs": ["en"], "writer": "bad"})
    assert bad.status_code == 400


def test_growth_offline_draft_uses_newest_cached_accounts_snapshot(client, project, monkeypatch):
    (project / ".env").write_text("POSTIZ_API_KEY=pk_offline_test\n", encoding="utf-8")
    db = Store(project)
    db.add("accounts", {"provider_url": "https://api.postiz.com/public/v1",
                        "items": [{"id": "acc-old", "name": "Old Account", "platform": "instagram"}]})
    db.add("accounts", {"provider_url": "https://api.postiz.com/public/v1",
                        "items": [{"id": "acc-new", "name": "New Account", "platform": "instagram"}]})
    (project / "out" / "test-rack").mkdir(parents=True, exist_ok=True)
    (project / "out" / "test-rack" / "reel.mp4").write_bytes(b"mp4")

    monkeypatch.setattr("reelfactory.web.growth.Postiz.accounts", lambda self: (_ for _ in ()).throw(OSError("offline")))

    offset = timezone(timedelta(hours=5, minutes=30))
    local_time = (datetime.now(timezone.utc) + timedelta(days=2)).astimezone(offset).strftime("%Y-%m-%dT%H:%M")
    res = client.post("/growth/posts", data={
        "video": "test-rack/reel.mp4",
        "account_id": "acc-new",
        "title": "Shelf video",
        "caption": "Buy today",
        "local_time": local_time,
        "display_offset": "+05:30",
    })
    assert res.status_code == 302
    posts = db.list("post")
    assert len(posts) == 1
    assert posts[0]["account_id"] == "acc-new"
