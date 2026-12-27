"""Playwright Chromium E2E tests for button calibration and dirty guards."""
from __future__ import annotations

import base64
from pathlib import Path
import threading

import pytest
from werkzeug.serving import make_server

from reelfactory.web.app import create_app


pytestmark = pytest.mark.e2e


_TINY_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP////////////////////////////////////////"
    "//////////////////////////////////////////////wgALCAABAAEBAREA/8QAFAABAAAA"
    "AAAAAAAAAAAAAAAAAP/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AN//Z"
)

_TINY_MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom\x00\x00\x00\x08free"


@pytest.fixture
def e2e_workspace(tmp_path: Path):
    """Isolated project folder with a product, photos, brand, and sample outputs."""
    root = tmp_path / "e2e_proj"
    prod = root / "products" / "test-rack"
    (prod / "photos").mkdir(parents=True)
    (prod / "photos" / "1.jpg").write_bytes(_TINY_JPEG)
    (prod / "photos" / "2.jpg").write_bytes(_TINY_JPEG)
    (prod / "product.yaml").write_text(
        "name_en: Steel Rack\n"
        "name_hi: स्टील रैक\n"
        "price: Rs 4499\n"
        "tone: value\n"
        "usp_en:\n"
        "  - Holds 150 kg per shelf\n"
        "  - Rust-resistant powder coat\n"
        "usp_hi:\n"
        "  - हर शेल्फ़ पर 150 किलो\n"
        "  - ज़ंग-रोधी कोटिंग\n",
        encoding="utf-8",
    )
    (root / "brand.yaml").write_text(
        "name: Test Steel Works\n"
        "tagline_en: Iron that lasts\n"
        "tagline_hi: लोहा जो चले\n"
        "city: Kanpur\n"
        "phone: '+91 90000 00000'\n"
        "whatsapp: '+91 90000 00000'\n"
        "primary_color: '#E4572E'\n"
        "secondary_color: '#0B0B0F'\n"
        "text_color: '#FFFFFF'\n",
        encoding="utf-8",
    )
    out_prod = root / "out" / "test-rack"
    out_prod.mkdir(parents=True)
    (out_prod / "demo.txt").write_text("Caption text for testing", encoding="utf-8")
    (out_prod / "keep.txt").write_text("Second caption file", encoding="utf-8")
    return root


@pytest.fixture
def live_server(e2e_workspace: Path, monkeypatch):
    """Run Flask app on an ephemeral localhost port against the isolated workspace."""
    app = create_app(
        brand_path=e2e_workspace / "brand.yaml",
        products_root=e2e_workspace / "products",
        out_root=e2e_workspace / "out",
    )
    app.config.update(TESTING=True)

    queue = app.extensions["render_queue"]
    monkeypatch.setattr(queue, "start", lambda: None)

    def _fake_build(prod, brand, lang, args=None, **kwargs):
        out_file = e2e_workspace / "out" / prod.folder.name / f"{prod.folder.name}-{lang}.mp4"
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(_TINY_MP4)
        return [str(out_file)]

    monkeypatch.setattr("reelfactory.pipeline.build.build_one", _fake_build)

    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", e2e_workspace
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.fixture(scope="session")
def pw_browser():
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def browser_page(pw_browser):
    context = pw_browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(7000)
    try:
        yield page
    finally:
        context.close()


def _track_dialogs(page):
    seen: list[str] = []

    def _on_dialog(dialog):
        seen.append(dialog.type)
        dialog.accept()

    page.on("dialog", _on_dialog)
    return seen


def _track_navigations(page):
    loads = [0]

    def _on_load(_):
        loads[0] += 1

    page.on("load", _on_load)
    return loads


def _arm_settled(page):
    page.evaluate("""() => {
        window.__settled = false;
        document.addEventListener('reel:enhance-settled', () => { window.__settled = true; }, { once: true });
    }""")


def _click_and_wait_settled(page, locator):
    _arm_settled(page)
    locator.click()
    page.wait_for_function("window.__settled === true")


def _generate_initial_draft(page):
    page.locator("#build-form .step-btn").nth(1).click()
    _click_and_wait_settled(page, page.locator("#preview-btn"))


def test_build_rewrite_in_place_no_beforeunload_and_no_page_reload(browser_page, live_server):
    base_url, _ = live_server
    dialogs = _track_dialogs(browser_page)
    browser_page.goto(f"{base_url}/products/test-rack/build")
    browser_page.evaluate("window.__calibToken = 'alive'")

    loads = _track_navigations(browser_page)
    _generate_initial_draft(browser_page)
    assert loads[0] == 0

    first_vo = browser_page.locator('#script-step-body textarea[name^="seg_vo_"]').first
    first_vo.fill("Hand-edited line before rewrite")
    first_vo.dispatch_event("change")

    rewrite_tool = browser_page.locator('[data-open-script-tool="rewrite-script-panel"]')
    rewrite_tool.scroll_into_view_if_needed()
    rewrite_tool.click()
    rewrite_btn = browser_page.locator('#rewrite-btn')
    rewrite_btn.scroll_into_view_if_needed()
    top_before = rewrite_btn.bounding_box()["y"]

    _click_and_wait_settled(browser_page, rewrite_btn)

    assert dialogs == [], f"Unexpected dialog(s) on Rewrite: {dialogs}"
    assert loads[0] == 0, "Rewrite should update in place via fetch instead of reloading the page"
    assert browser_page.evaluate("window.__calibToken") == "alive"
    top_after = browser_page.locator('#rewrite-btn').bounding_box()["y"]
    assert abs(top_after - top_before) < 24

    browser_page.locator('#script-step-body textarea[name^="seg_vo_"]').first.fill("Unsaved edit after rewrite")
    browser_page.locator('a[href="/"]:visible').first.click()
    assert "beforeunload" in dialogs


def test_build_save_load_delete_saved_script_in_place_and_confirm_dialog(browser_page, live_server):
    base_url, _ = live_server
    dialogs = _track_dialogs(browser_page)
    browser_page.goto(f"{base_url}/products/test-rack/build")
    browser_page.evaluate("window.__calibToken = 'alive'")
    loads = _track_navigations(browser_page)
    _generate_initial_draft(browser_page)

    save_tool_btn = browser_page.locator('[data-open-script-tool="save-script-panel"]')
    save_tool_btn.scroll_into_view_if_needed()
    save_tool_btn.click()
    browser_page.locator('input[name="save_name"]').fill("calibrated-v1")
    browser_page.locator('#script-step-body textarea[name^="seg_vo_"]').first.fill("Saved custom script line")

    _click_and_wait_settled(browser_page, browser_page.locator('#save-script-panel button[formaction*="/script/save"]'))

    assert dialogs == []
    assert loads[0] == 0
    assert "Saved" in browser_page.locator("#save-script-panel").inner_text()
    assert "calibrated-v1" in browser_page.locator("#saved-scripts").text_content()

    dirty_check = browser_page.evaluate("window.ReelGuard && window.ReelGuard.isDirty(document.getElementById('build-form'))")
    assert dirty_check is False

    # Open Saved scripts panel if closed, change text, then load saved script (with confirm dialog).
    browser_page.locator('#script-step-body textarea[name^="seg_vo_"]').first.fill("Temporary change")
    saved_details = browser_page.locator("#saved-scripts details#saved-scripts-panel")
    if not saved_details.evaluate("el => el.open"):
        saved_details.locator("> summary").click()

    browser_page.locator('#saved-scripts button[name="load_pick"]').first.click()
    dialog = browser_page.locator("dialog.confirm-dialog")
    assert dialog.is_visible()
    _click_and_wait_settled(browser_page, dialog.locator("[data-confirm-ok]"))
    assert "Saved custom script line" in browser_page.locator('#script-step-body textarea[name^="seg_vo_"]').first.input_value()
    assert loads[0] == 0

    # Delete saved script -> Cancel preserves it, Confirm deletes it.
    saved_details = browser_page.locator("#saved-scripts details#saved-scripts-panel")
    if not saved_details.evaluate("el => el.open"):
        saved_details.locator("> summary").click()

    browser_page.locator('#saved-scripts button[name="delete_pick"]').first.click()
    dialog = browser_page.locator("dialog.confirm-dialog")
    assert dialog.is_visible()
    dialog.locator("[data-confirm-cancel]").click()
    assert not dialog.is_visible()
    assert "calibrated-v1" in browser_page.locator("#saved-scripts").inner_text()

    browser_page.locator('#saved-scripts button[name="delete_pick"]').first.click()
    _click_and_wait_settled(browser_page, dialog.locator("[data-confirm-ok]"))
    assert dialogs == []
    assert loads[0] == 0


def test_build_queue_in_place_and_delete_outputs_with_single_reveal(browser_page, live_server):
    base_url, e2e_proj = live_server
    dialogs = _track_dialogs(browser_page)
    browser_page.goto(f"{base_url}/products/test-rack/build")
    loads = _track_navigations(browser_page)
    _generate_initial_draft(browser_page)

    browser_page.locator('#build-form .step-btn').nth(2).click()
    _click_and_wait_settled(browser_page, browser_page.locator("#queue-btn"))
    assert loads[0] == 0
    assert dialogs == []
    assert "Added to the background render queue" in browser_page.locator("#queue-status-slot").inner_text()

    browser_page.locator("details.output-library summary").click()
    reveal_calls = []
    browser_page.route("**/outputs/reveal", lambda route: (reveal_calls.append(route.request.url), route.fulfill(status=200, json={"ok": True})))
    browser_page.locator('[data-reveal-output="demo.txt"]').click()
    browser_page.wait_for_timeout(150)
    assert len(reveal_calls) == 1

    browser_page.locator('input.output-check[value="demo.txt"]').check()
    browser_page.locator("#delete-btn").click()
    dialog = browser_page.locator("dialog.confirm-dialog")
    assert dialog.is_visible()
    dialog.locator("[data-confirm-cancel]").click()
    assert (e2e_proj / "out" / "test-rack" / "demo.txt").exists()

    browser_page.locator("#delete-btn").click()
    _click_and_wait_settled(browser_page, dialog.locator("[data-confirm-ok]"))
    assert not (e2e_proj / "out" / "test-rack" / "demo.txt").exists()
    assert loads[0] == 0
    assert dialogs == []


def test_render_jobs_cancel_confirm_does_not_delete_and_actions_swap(browser_page, live_server):
    base_url, _ = live_server
    browser_page.goto(f"{base_url}/products/test-rack/build")
    _generate_initial_draft(browser_page)
    browser_page.locator('#build-form .step-btn').nth(2).click()
    _click_and_wait_settled(browser_page, browser_page.locator("#queue-btn"))

    browser_page.goto(f"{base_url}/renders")
    loads = _track_navigations(browser_page)

    empty_alerts = browser_page.evaluate(
        """() => Array.from(document.querySelectorAll('[role="alert"]')).filter(el => !el.textContent.trim()).length"""
    )
    assert empty_alerts == 0

    job_cards = browser_page.locator("article[data-job]")
    assert job_cards.count() == 1
    browser_page.locator('form[data-action="delete"] button[type="submit"]').first.click()
    dialog = browser_page.locator("dialog.confirm-dialog")
    assert dialog.is_visible()
    dialog.locator("[data-confirm-cancel]").click()
    assert job_cards.count() == 1

    _click_and_wait_settled(browser_page, browser_page.locator('form[data-action="cancel"] button[type="submit"]').first)
    assert loads[0] == 0
    assert "Cancelled" in browser_page.locator('[data-field="status"]').first.inner_text()


def test_product_create_and_edit_save_calibration(browser_page, live_server):
    base_url, _ = live_server
    dialogs = _track_dialogs(browser_page)

    browser_page.goto(f"{base_url}/products/new")
    browser_page.locator('input[name="slug"]').fill("fresh-shelf")
    browser_page.locator('input[name="name_en"]').fill("Fresh Shelf")
    browser_page.locator('input[name="name_hi"]').fill("नया शेल्फ़")
    # Advance Step 1 -> Step 2 -> Step 3 using visible Next buttons on /products/new.
    browser_page.locator('[data-wizard-next]:visible').click()
    browser_page.locator('[data-wizard-next]:visible').click()
    browser_page.locator('form.wizard button[type="submit"]:visible').first.click()
    browser_page.wait_for_url("**/products/fresh-shelf/edit**")
    assert dialogs == []

    browser_page.evaluate("window.__calibToken = 'alive'")
    loads = _track_navigations(browser_page)
    browser_page.locator('input[name="price"]').fill("Rs 5,200")
    _click_and_wait_settled(browser_page, browser_page.locator(".product-rail-actions button[type='submit']"))
    assert loads[0] == 0
    assert dialogs == []
    assert "Product saved." in browser_page.locator("#product-notices").inner_text()
    assert browser_page.evaluate("window.__calibToken") == "alive"

    browser_page.locator('a[href="/"]').first.click()
    assert dialogs == []


def test_brand_preserves_tab_and_nav_guard(browser_page, live_server):
    base_url, _ = live_server
    dialogs = _track_dialogs(browser_page)
    browser_page.goto(f"{base_url}/brand")
    browser_page.evaluate("window.__calibToken = 'alive'")
    loads = _track_navigations(browser_page)

    browser_page.locator('#tab-2').click()
    field = browser_page.locator('#panel-2 input[type="text"]').first
    field.fill("#112233")
    _click_and_wait_settled(browser_page, browser_page.locator('#brand-form button[type="submit"]'))
    assert loads[0] == 0
    assert browser_page.locator("#tab-2").get_attribute("aria-selected") == "true"
    assert "Brand settings saved." in browser_page.locator("#brand-notices").inner_text()
    browser_page.locator('a[href="/"]').first.click()
    assert dialogs == []


def test_mobile_viewport_and_reduced_motion(pw_browser, live_server):
    base_url, _ = live_server
    context = pw_browser.new_context(
        viewport={"width": 390, "height": 844},
        reduced_motion="reduce",
    )
    page = context.new_page()
    page.set_default_timeout(7000)
    try:
        page.goto(f"{base_url}/products/test-rack/build")
        assert page.evaluate("document.documentElement.scrollWidth > window.innerWidth") is False

        _generate_initial_draft(page)
        page.locator('[data-open-script-tool="rewrite-script-panel"]').click()
        _click_and_wait_settled(page, page.locator('#rewrite-btn'))
        assert page.evaluate("document.documentElement.scrollWidth > window.innerWidth") is False
        actions = page.locator("#script-step-body .scene-actions").first.locator("button:visible")
        assert min(box["x"] for box in (actions.nth(i).bounding_box() for i in range(actions.count()))) >= 0
    finally:
        context.close()


def test_js_disabled_fallback_build_save_and_queue(pw_browser, live_server):
    base_url, _ = live_server
    context = pw_browser.new_context(java_script_enabled=False)
    page = context.new_page()
    page.set_default_timeout(7000)
    try:
        page.goto(f"{base_url}/products/test-rack/build")
        with page.expect_navigation(wait_until="load"):
            page.locator("#preview-btn").click()
        page.locator('textarea[name^="seg_vo_"]').first.fill("No-JS preserved draft")
        with page.expect_navigation(wait_until="load"):
            page.locator("#queue-btn").click()
        assert "Added to the background render queue" in page.content()
        assert "No-JS preserved draft" in page.locator('textarea[name^="seg_vo_"]').first.input_value()
    finally:
        context.close()


def _script_fields(page):
    return page.evaluate("""() => Array.from(document.querySelectorAll('#script-step-body .segment-row')).map(row =>
        ['role', 'vo', 'overlay', 'photo'].map(part => row.querySelector(`[name*="seg_${part}_"]`).value))""")


def test_rewrite_line_updates_only_its_row_in_place(browser_page, live_server):
    base_url, _ = live_server
    page = browser_page
    dialogs = _track_dialogs(page)
    page.goto(f"{base_url}/products/test-rack/build")
    page.evaluate("window.__calibToken = 'alive'")
    loads = _track_navigations(page)
    _generate_initial_draft(page)

    rows = page.locator("#script-step-body .segment-rows").first.locator(".segment-row")
    rows.nth(0).locator("textarea").fill("Unsaved edit in another scene")
    rows.nth(3).locator(".seg-photo-select").select_option("1.jpg")
    before = _script_fields(page)
    button = rows.nth(2).locator("[data-rewrite-line]")
    button.scroll_into_view_if_needed()
    top, scroll = button.bounding_box()["y"], page.evaluate("scrollY")

    with page.expect_response("**/fact-check"):
        with page.expect_response("**/script/rewrite-line") as sent:
            button.click()
        assert sent.value.status == 200
    after = _script_fields(page)
    assert after[2][1] == sent.value.json()["voice"] != before[2][1]
    assert after[2][2] == sent.value.json()["on_screen"]
    assert after[2][0] == before[2][0] and after[2][3] == before[2][3]
    assert after[:2] + after[3:] == before[:2] + before[3:]
    assert loads[0] == 0 and dialogs == []
    assert page.evaluate("window.__calibToken") == "alive"
    assert page.evaluate("scrollY") == scroll and abs(button.bounding_box()["y"] - top) < 2
    assert page.evaluate("window.ReelGuard.isDirty(document.getElementById('build-form'))")

    page.locator('a[href="/"]:visible').first.click()
    assert dialogs == ["beforeunload"]


def test_rewrite_line_failure_and_mid_flight_edit_keep_the_line(browser_page, live_server):
    base_url, _ = live_server
    page = browser_page
    page.goto(f"{base_url}/products/test-rack/build")
    _generate_initial_draft(page)
    row = page.locator("#script-step-body .segment-row").nth(2)
    before = _script_fields(page)

    page.route("**/script/rewrite-line", lambda route: route.fulfill(
        status=400, json={"ok": False, "error": "The writer is unavailable."}))
    row.locator("[data-rewrite-line]").click()
    error = row.locator('.line-status[data-state="error"]')
    error.wait_for()
    assert error.inner_text() == "The writer is unavailable."
    assert _script_fields(page) == before
    assert row.locator("[data-rewrite-line]").is_enabled()

    page.unroute("**/script/rewrite-line")
    # Enter in a caption field must not press a row's Rewrite line button.
    calls = []
    page.on("request", lambda request: calls.append(request.url) if "rewrite-line" in request.url else None)
    row.locator('input[name*="seg_overlay_"]').press("Enter")
    page.wait_for_timeout(200)
    assert calls == []

    held = []
    page.route("**/script/rewrite-line", lambda route: held.append(route))
    row.locator("[data-rewrite-line]").click()
    page.wait_for_function("document.querySelector('[data-rewrite-line][aria-busy]')")
    row.locator("textarea").fill("Typed while waiting")
    while not held:
        page.wait_for_timeout(20)
    held[0].fulfill(json={"ok": True, "index": 2, "role": "usp", "voice": "Late", "on_screen": "Late", "fact_check": {}})
    row.get_by_text("your words were kept").wait_for()
    assert row.locator("textarea").input_value() == "Typed while waiting"


def test_rewrite_line_works_without_javascript(pw_browser, live_server):
    base_url, _ = live_server
    context = pw_browser.new_context(java_script_enabled=False, viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(7000)
    try:
        page.goto(f"{base_url}/products/test-rack/build")
        with page.expect_navigation(wait_until="load"):
            page.locator("#preview-btn").click()
        rows = page.locator("#script-panel-hi .segment-row")
        rows.nth(0).locator("textarea").fill("मेरी बिना सेव की हुई पंक्ति")
        words = [rows.nth(i).locator("textarea").input_value() for i in range(rows.count())]
        with page.expect_navigation(wait_until="load"):
            rows.nth(2).locator("[data-rewrite-line]").click()
        after = [rows.nth(i).locator("textarea").input_value() for i in range(rows.count())]
        assert after[2] != words[2]
        assert after[:2] + after[3:] == words[:2] + words[3:]
        # The fragment lands the reader back on the row they pressed.
        box = rows.nth(2).bounding_box()
        header = page.locator("header").first.bounding_box()
        assert header["y"] + header["height"] <= box["y"] < 900
    finally:
        context.close()


def test_debug_model_calls_distinguish_missing_and_zero_tokens(live_server, browser_page):
    url, _ = live_server
    page = browser_page
    metadata = dict(provider="local", model="llama3.2:3b", input_tokens=12, output_tokens=0,
                    reasoning_tokens=None, latency_ms=195, finish_reason="stop")
    run = dict(id="one", route="/script", started="now", status="completed", seconds=1, dropped=0,
               events=[dict(label="LLM completion", elapsed=1, details=metadata)])
    page.route("**/debug/data", lambda route: route.fulfill(json={"runs": [run]}))
    page.goto(url + "/debug")
    row = page.locator("#debug-llm-rows tr")
    row.wait_for()
    assert row.locator("td").all_text_contents() == ["local", "llama3.2:3b", "12", "0", "-", "195", "stop"]
    assert page.get_by_role("columnheader", name="Latency (ms)").is_visible()
