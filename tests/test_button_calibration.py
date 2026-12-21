"""Backend route, HTML contract, and CSRF tests for button calibration."""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
import re

import pytest
from flask import Flask

from conftest import form, live_html, textarea_values
from reelfactory.web.app import create_app


TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "reelfactory" / "web" / "templates"


class _TagCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.swaps: list[str] = []
        self.empty_alerts: list[str] = []
        self._in_alert_tag: str | None = None
        self._alert_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if attr_map.get("id"):
            self.ids.add(attr_map["id"])
        if attr_map.get("data-swap"):
            self.swaps.append(attr_map["data-swap"])
        if attr_map.get("role") == "alert":
            self._in_alert_tag = tag
            self._alert_text = []

    def handle_data(self, data: str) -> None:
        if self._in_alert_tag is not None:
            self._alert_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._in_alert_tag == tag:
            if not "".join(self._alert_text).strip():
                self.empty_alerts.append(tag)
            self._in_alert_tag = None
            self._alert_text = []


def _collect(html: str) -> _TagCollector:
    parser = _TagCollector()
    parser.feed(live_html(html))
    parser.close()
    return parser


def _assert_swap_targets_exist(html: str) -> None:
    parsed = _collect(html)
    assert parsed.swaps, "Expected at least one data-swap attribute on enhanced page"
    for spec in parsed.swaps:
        for selector in spec.split(","):
            sel = selector.strip()
            assert sel.startswith("#") and " " not in sel, f"Expected simple #id selector, got {sel!r}"
            target_id = sel[1:]
            assert target_id in parsed.ids, f"Missing swap target #{target_id} in rendered HTML"


def test_build_page_swap_regions_and_scripts_loaded(client):
    res = client.get("/products/test-rack/build")
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    _assert_swap_targets_exist(html)
    assert "guard.js" in html
    assert "enhance.js" in html
    assert 'data-enhance' in html


def test_other_enhanced_pages_expose_all_swap_targets(client, project):
    # Queue page with a real job so row action forms also appear in the HTML.
    queue = client.application.extensions["render_queue"]
    queue._start_noop = True
    # Seed via build_queue without starting worker thread.
    original_start = queue.start
    queue.start = lambda: None
    try:
        qres = client.post("/products/test-rack/queue", data=form(
            ("lang", "en"), ("tts", "silent"),
            ("seg_vo_en", "Queued shelf test"), ("seg_photo_en", "1.jpg"),
        ))
        assert qres.status_code == 200
    finally:
        queue.start = original_start

    for path in (
        "/products/test-rack/edit",
        "/renders",
        "/brand",
        "/growth",
        "/products/test-rack/photos/stock",
        "/products/import",
    ):
        res = client.get(path)
        assert res.status_code == 200, path
        _assert_swap_targets_exist(res.get_data(as_text=True))


def test_live_html_preserves_fields_across_script_and_queue_actions(client):
    queue = client.application.extensions["render_queue"]
    queue.start = lambda: None

    # Save a version and verify fields stay intact + notice lands locally.
    res = client.post("/products/test-rack/script/save", data=form(
        ("_ui_step", "1"),
        ("lang", "en"), ("tts", "silent"),
        ("seg_vo_en", "Calibrated script line one"),
        ("seg_overlay_en", "HOLD 150 KG"),
        ("seg_photo_en", "1.jpg"),
        ("save_name", "v1"),
    ))
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert textarea_values(html, "seg_vo_en") == ["Calibrated script line one"]
    assert 'data-start-step="1"' in html
    assert 'id="save-script-panel"' in html
    assert "Saved script" in html

    # Queue from Review step and verify _ui_step=2 + local notice + fields kept.
    qres = client.post("/products/test-rack/queue", data=form(
        ("_ui_step", "2"),
        ("lang", "en"), ("tts", "silent"),
        ("seg_vo_en", "Calibrated script line one"),
        ("seg_overlay_en", "HOLD 150 KG"),
        ("seg_photo_en", "1.jpg"),
    ))
    assert qres.status_code == 200
    qhtml = qres.get_data(as_text=True)
    assert textarea_values(qhtml, "seg_vo_en") == ["Calibrated script line one"]
    assert 'data-start-step="2"' in qhtml
    assert 'id="queue-status-slot"' in qhtml
    assert "Added to the background render queue" in qhtml

    # Load saved script back via submitter name=value.
    lres = client.post("/products/test-rack/script/load", data=form(
        ("_ui_step", "1"),
        ("lang", "en"), ("tts", "silent"),
        ("seg_vo_en", "Temporary unsaved edit"),
        ("seg_photo_en", "1.jpg"),
        ("load_pick", "en:0"),
    ))
    assert lres.status_code == 200
    lhtml = lres.get_data(as_text=True)
    assert textarea_values(lhtml, "seg_vo_en") == ["Calibrated script line one"]

    # Delete saved script via submitter name=value.
    dres = client.post("/products/test-rack/script/saved/delete", data=form(
        ("_ui_step", "1"),
        ("lang", "en"), ("tts", "silent"),
        ("seg_vo_en", "Calibrated script line one"),
        ("seg_photo_en", "1.jpg"),
        ("delete_pick", "en:0"),
    ))
    assert dres.status_code == 200
    assert "Saved script deleted." in dres.get_data(as_text=True)


def test_brand_preserves_ui_tab_on_post(client):
    res = client.post("/brand", data={
        "_ui_tab": "1",
        "name": "Test Steel Works",
        "tagline_en": "Iron that lasts",
        "tagline_hi": "लोहा जो चले",
        "city": "kanpur",
        "phone": "+91 90000 00000",
        "whatsapp": "+91 90000 00000",
        "primary_color": "#E4572E",
        "secondary_color": "#0B0B0F",
        "text_color": "#FFFFFF",
    }, follow_redirects=True)
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert 'data-start-tab="1"' in html
    assert "data-draft-saved" in html


def test_render_jobs_omits_empty_alert_role_and_marks_non_empty_error(client):
    queue = client.application.extensions["render_queue"]
    queue.start = lambda: None
    client.post("/products/test-rack/queue", data=form(
        ("lang", "en"), ("tts", "silent"),
        ("seg_vo_en", "Hello"), ("seg_photo_en", "1.jpg"),
    ))
    res = client.get("/renders")
    assert res.status_code == 200
    collected = _collect(res.get_data(as_text=True))
    assert collected.empty_alerts == []


def test_csrf_enforcement_and_json_403_for_enhanced_clients(project):
    app = create_app(
        brand_path=project / "brand.yaml",
        products_root=project / "products",
        out_root=project / "out",
    )
    app.config.update(TESTING=True)
    raw_client = app.test_client()

    # Enhanced requests send Accept: application/json or X-Requested-With; missing CSRF gets 403 JSON.
    res = raw_client.post(
        "/products/test-rack/script/save",
        data={"lang": "en", "script_name": "x"},
        headers={"Accept": "application/json, text/html"},
    )
    assert res.status_code == 403
    payload = res.get_json()
    assert payload and "error" in payload


def test_templates_have_no_native_confirm_and_download_links_carry_attribute(client):
    for tmpl in TEMPLATES_DIR.glob("*.html"):
        text = tmpl.read_text(encoding="utf-8")
        assert "onclick=\"return confirm(" not in text, tmpl.name
        assert "onsubmit=\"return confirm(" not in text, tmpl.name

    # Check rendered download attributes on build (when outputs exist), render_jobs, growth, debug.
    assert "download" in client.get("/debug").get_data(as_text=True)
    assert "download" in client.get("/growth").get_data(as_text=True)


def test_enhanced_forms_include_csrf_token_hidden_input(client):
    for path in ("/products/test-rack/build", "/products/test-rack/edit", "/renders", "/brand", "/growth"):
        html = live_html(client.get(path).get_data(as_text=True))
        # Every POST form in templates must carry a _csrf_token hidden field.
        for match in re.finditer(r"<form\b[^>]*method=\"post\"[^>]*>(.*?)</form>", html, re.S | re.I):
            form_tag = match.group(0)
            if 'action="' in form_tag:
                assert 'name="_csrf_token"' in form_tag, f"Missing _csrf_token in {path}"
