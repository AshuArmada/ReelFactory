"""Reopening a queued render puts its exact reviewed inputs back in the editor."""
import json
import shutil

import pytest

from conftest import field_values, form, live_html, selected_photos, textarea_values


@pytest.fixture
def queue(app, monkeypatch):
    value = app.extensions["render_queue"]
    monkeypatch.setattr(value, "start", lambda: None)
    return value


def queue_job(client, queue, **extra):
    data = form(("lang", "en"), ("lang", "hi"), ("aspect", "9:16"), ("aspect", "1:1"),
                ("seg_vo_en", "Exact hook words."), ("seg_vo_en", "Second line, Rs 999."),
                ("seg_role_en", "hook"), ("seg_role_en", "price"),
                ("seg_overlay_en", "Hook overlay"), ("seg_overlay_en", "Price overlay"),
                ("seg_photo_en", "3.jpg"), ("seg_photo_en", "1.jpg"),
                seg_vo_hi="हिंदी पंक्ति", seg_role_hi="hook", seg_overlay_hi="ओवरले", seg_photo_hi="2.jpg",
                tts="silent", preset="ultrafast", voice_rate="-10%", voice_delivery="Slow and warm",
                visual_effects="none", effect_strength="0.4", no_music="on", **extra)
    response = client.post("/products/test-rack/queue", data=data)
    assert response.status_code == 200, response.get_data(as_text=True)
    return queue.jobs()[0]


def test_reopen_hydrates_exact_script_photos_aspects_and_settings(client, queue, project):
    before = (project / "products/test-rack/product.yaml").read_bytes()
    job = queue_job(client, queue)
    response = client.get(f"/renders/{job['id']}/reopen")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Reopened from the render queue" in html
    assert textarea_values(html, "seg_vo_en") == ["Exact hook words.", "Second line, Rs 999."]
    assert field_values(html, "seg_overlay_en") == ["Hook overlay", "Price overlay"]
    assert textarea_values(html, "seg_vo_hi") == ["हिंदी पंक्ति"]
    # Hindi comes first in the editor (LANGS order), then English.
    assert selected_photos(html) == ["2.jpg", "3.jpg", "1.jpg"]
    live = live_html(html)
    assert '<option value="price" selected>price</option>' in live
    assert {a for a in ("9:16", "4:5", "1:1", "16:9")
            if f'name="aspect" value="{a}" checked' in live} == {"9:16", "1:1"}
    assert 'value="silent" selected' in live and 'value="ultrafast" selected' in live
    assert 'value="-10%" selected' in live
    assert "Slow and warm" in live
    # Claims are checked on reopen too (Rs 999 is not the product's price).
    assert "Check these claims" in html
    assert (project / "products/test-rack/product.yaml").read_bytes() == before, "reopen must not write"


def test_reopen_restores_picked_versions(client, queue):
    data = form(("build_versions", "en:0"), ("build_versions", "en:2"),
                lang="en", aspect="9:16", tts="silent", preset="ultrafast",
                ver0_seg_vo_en="First version hook", ver0_seg_role_en="hook", ver0_seg_photo_en="1.jpg",
                ver2_seg_vo_en="Third version hook", ver2_seg_role_en="hook", ver2_seg_photo_en="2.jpg")
    assert client.post("/products/test-rack/queue", data=data).status_code == 200
    html = client.get(f"/renders/{queue.jobs()[0]['id']}/reopen").get_data(as_text=True)
    assert "First version hook" in html and "Third version hook" in html
    assert 'value="en:0"' in html and 'value="en:2"' in html


def test_deleted_photo_is_reported_and_falls_back(client, queue, project):
    job = queue_job(client, queue)
    (project / "products/test-rack/photos/3.jpg").unlink()
    response = client.get(f"/renders/{job['id']}/reopen")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Missing media:" in html and "3.jpg" in html
    english_first = selected_photos(html)[1]
    assert english_first != "3.jpg" and english_first in {"1.jpg", "2.jpg"}


def test_missing_product_is_a_clear_404(client, queue, project):
    job = queue_job(client, queue)
    shutil.rmtree(project / "products/test-rack")
    response = client.get(f"/renders/{job['id']}/reopen")
    assert response.status_code == 404
    assert "no longer exists" in response.get_data(as_text=True)


def test_unknown_job_is_404(client, queue):
    response = client.get("/renders/not-a-job/reopen")
    assert response.status_code == 404
    assert "no longer exists" in response.get_data(as_text=True)


@pytest.mark.parametrize("damage", [
    lambda path: path.write_text("{not json", encoding="utf-8"),
    lambda path: path.write_text(json.dumps({"schema": 1, "runs": []}), encoding="utf-8"),
    lambda path: path.write_text(json.dumps({"schema": 1, "runs": [{"lang": "xx", "segments": []}]}), encoding="utf-8"),
    lambda path: path.unlink(),
])
def test_damaged_recipe_is_a_clear_400(client, queue, project, damage):
    job = queue_job(client, queue)
    damage(queue.root / "snapshots" / job["snapshot"] / "recipe.json")
    response = client.get(f"/renders/{job['id']}/reopen")
    assert response.status_code == 400
    text = response.get_data(as_text=True)
    assert "Render queue" in text and "recipe" in text.lower()


def test_render_queue_lists_reopen_links(client, queue):
    job = queue_job(client, queue)
    html = client.get("/renders").get_data(as_text=True)
    assert f'href="/renders/{job["id"]}/reopen"' in html
    assert "Reopen in editor" in html
