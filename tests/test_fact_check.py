"""Advisory claim guardrail: grounded facts pass, invented numbers are flagged."""
import json
from pathlib import Path

import pytest

from reelfactory import fact_check
from reelfactory.config import Brand, Product
from reelfactory.script import Segment
from conftest import form, read_yaml, write_yaml


def product(**extra):
    data = dict(slug="rack", dir=Path("."), name_en="Steel Rack", name_hi="स्टील रैक", photos=[],
                price="₹2,499", old_price="₹3,200", warranty="1 year", delivery="Free delivery in 3 days",
                specs={"Load": "100 kg per shelf", "Height": "180 cm"}, offer="20% off this week")
    data.update(extra)
    return Product(**data)


def kinds(result):
    return [(i["kind"], i["scene"], i["field"], i["text"]) for i in result["issues"]]


def test_grounded_prices_specs_and_offers_pass():
    segments = [
        Segment("hook", "Only ₹2499 — was Rs. 3,200!", "100 kg per shelf"),
        Segment("usp", "180 cm tall, 1 year warranty, delivered in 3 days.", "20% off"),
    ]
    result = fact_check.check_script(product(), Brand(), segments, "en")
    assert result["issues"] == []
    assert result["summary"] == {"ungrounded": 0, "avoid": 0, "must_say": 0, "total": 0}


def test_invented_price_warranty_and_discount_are_flagged_per_scene_and_field():
    segments = [
        Segment("hook", "Now just ₹1,999!", "Built to last"),
        Segment("proof", "Backed by a 5 year warranty.", "50% off today"),
    ]
    result = fact_check.check_script(product(), Brand(), segments, "en")
    assert kinds(result) == [
        ("ungrounded", 1, "vo", "₹1,999"),
        ("ungrounded", 2, "vo", "5 year"),
        ("ungrounded", 2, "overlay", "50%"),
    ]
    assert result["summary"]["ungrounded"] == 3


def test_hindi_units_digits_and_lakh_scaling():
    prod = product(warranty_hi="1 साल", price="₹1.5 lakh")
    ok = fact_check.check_script(prod, Brand(), [Segment("usp", "१ साल की वारंटी, कीमत 150000 रुपये", "")], "hi")
    assert ok["issues"] == []
    bad = fact_check.check_script(prod, Brand(), [Segment("usp", "3 साल की वारंटी", "200 किलो")], "hi")
    assert [i["text"] for i in bad["issues"]] == ["3 साल", "200 किलो"]


def test_ordinary_words_and_bare_numbers_are_not_claims():
    segments = [Segment("hook", "2 in 1 design, 3 great reasons, call 98765 43210", "Top 10")]
    assert fact_check.check_script(product(), Brand(), segments, "en")["issues"] == []


def test_brand_facts_ground_claims():
    brand = Brand(established="Serving since 1998, 25 years")
    segments = [Segment("proof", "Trusted for 25 years.", "")]
    assert fact_check.check_script(product(), brand, segments, "en")["issues"] == []


def test_avoid_and_must_say():
    prod = product(avoid=["cheapest", "guaranteed"], must_say=["Free delivery", "Made in India"])
    segments = [Segment("hook", "The CHEAPEST rack in town", "Free delivery"),
                Segment("cta", "Order now", "Guaranteed quality")]
    result = fact_check.check_script(prod, Brand(), segments, "en")
    assert kinds(result) == [
        ("avoid", 1, "vo", "cheapest"),
        ("avoid", 2, "overlay", "guaranteed"),
        ("must_say", None, None, "Made in India"),
    ]


def test_hindi_must_say_list_wins_for_hindi():
    prod = product(must_say=["Free delivery"], must_say_hi=["मुफ़्त डिलीवरी"])
    result = fact_check.check_script(prod, Brand(), [Segment("cta", "आज ही मँगाएँ, मुफ़्त डिलीवरी", "")], "hi")
    assert result["issues"] == []


def test_segments_may_be_plain_dicts():
    result = fact_check.check_script(product(), Brand(), [{"vo": "₹999 only", "overlay": ""}], "en")
    assert kinds(result) == [("ungrounded", 1, "vo", "₹999")]


def test_manifest_is_json_and_carries_no_secrets_or_urls():
    brand = Brand(local_base_url="http://user:secret@localhost:11434/v1", gemini_script_model="gemini-x",
                  elevenlabs_voice_en="voice-id-123", phone="+91 98765 43210")
    runs = [{"lang": "en", "segments": [{"role": "hook", "vo": "Now ₹1,999", "overlay": "1 year warranty"}],
             "photos": ["1.jpg"], "variant_tag": "_v2"}]
    manifest = fact_check.claims_manifest(product(), brand, runs)
    text = json.dumps(manifest, ensure_ascii=False)
    for secret in ("secret", "localhost", "gemini-x", "voice-id-123", "local_base_url"):
        assert secret not in text
    assert manifest["facts"]["price"] == "₹2,499"
    assert manifest["facts"]["brand_phone"] == "+91 98765 43210"
    run = manifest["runs"][0]
    assert run["variant_tag"] == "_v2"
    assert run["claims"] == ["₹1,999", "1 year warranty"[:6]]
    assert run["summary"]["ungrounded"] == 1
    assert manifest["advisory"] is True and manifest["checked_at"]


# --------------------------------------------------------------------- web


def test_fact_check_route_reads_only_that_languages_rows(client):
    data = form(("seg_vo_en", "Only Rs 4,499"), ("seg_vo_en", ""), ("seg_vo_en", "Now Rs 999"),
                ("seg_overlay_en", ""), ("seg_overlay_en", ""), ("seg_overlay_en", "70% off"),
                lang="en", seg_vo_hi="₹1")
    response = client.post("/products/test-rack/fact-check", data=data)
    assert response.status_code == 200
    body = response.get_json()
    # The blank middle row still counts, so scene numbers match the page.
    assert [(i["scene"], i["field"], i["text"]) for i in body["issues"]] == [(3, "vo", "Rs 999"), (3, "overlay", "70%")]


@pytest.mark.parametrize("slug, lang, status", [("test-rack", "fr", 400), ("missing", "en", 404),
                                                ("Test-Rack", "en", 404)])
def test_fact_check_route_rejects_bad_input(client, slug, lang, status):
    assert client.post(f"/products/{slug}/fact-check", data={"lang": lang}).status_code == status


def test_build_page_shows_fact_notes_without_javascript(client, project):
    data = form(lang="en", aspect="9:16", tts="silent", preset="ultrafast",
                seg_vo_en="Now only Rs 999!", seg_role_en="price", seg_overlay_en="", seg_photo_en="1.jpg")
    # Deleting a saved output re-renders the editor from posted rows: a
    # cheap, render-free path through the same preview code.
    html = client.post("/products/test-rack/build/delete", data=data).get_data(as_text=True)
    assert "Check these claims" in html
    assert "Rs 999" in html and "Advisory" in html
    clean = form(lang="en", seg_vo_en="Just Rs 4,499.", seg_role_en="price", seg_overlay_en="", seg_photo_en="1.jpg")
    html = client.post("/products/test-rack/build/delete", data=clean).get_data(as_text=True)
    assert 'data-fact-notes data-lang="en" aria-live="polite" hidden' in html


def test_queue_writes_claims_manifest_into_the_snapshot(client, app, project, monkeypatch):
    queue = app.extensions["render_queue"]
    monkeypatch.setattr(queue, "start", lambda: None)
    data = form(lang="en", aspect="9:16", tts="silent", preset="ultrafast",
                seg_vo_en="Now only Rs 999!", seg_role_en="price", seg_overlay_en="", seg_photo_en="1.jpg")
    assert client.post("/products/test-rack/queue", data=data).status_code == 200
    job = queue.jobs()[0]
    folder = queue.root / "snapshots" / job["snapshot"]
    manifest = json.loads((folder / "claims_manifest.json").read_text(encoding="utf-8"))
    assert manifest["runs"][0]["issues"][0]["text"] == "Rs 999"
    # Covered by the snapshot checksums, like the media.
    assert "claims_manifest.json" in queue.recipe(job)["assets"]
    assert read_yaml(project / "products/test-rack/product.yaml")["price"] == "Rs 4,499"


def test_write_claims_sidecar_never_fails_a_render(tmp_path, capsys):
    from reelfactory import cli
    video = tmp_path / "rack_en_9x16.mp4"
    video.write_bytes(b"video")
    cli._write_claims(video, product(), Brand(), "en", [Segment("hook", "₹1,999", "")], "")
    data = json.loads((tmp_path / "rack_en_9x16.claims.json").read_text(encoding="utf-8"))
    assert data["runs"][0]["summary"]["ungrounded"] == 1
    cli._write_claims(tmp_path / "missing-dir" / "x.mp4", product(), Brand(), "en", [], "")
    assert "could not write the claims record" in capsys.readouterr().out
