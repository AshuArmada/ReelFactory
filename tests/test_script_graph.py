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


@pytest.fixture
def reviews(graph, project):
    pytest.importorskip("langgraph.checkpoint.sqlite")
    from reelfactory.script_runs import ScriptRuns
    return ScriptRuns(project)


def test_reopen_checkpoint_and_resume_without_model(graph, tmp_path, monkeypatch):
    sqlite = pytest.importorskip("langgraph.checkpoint.sqlite")
    from langgraph.types import Command
    from reelfactory import fact_check, script_runs
    product, brand, rows = brief(tmp_path)
    model = Mock(return_value=raw(rows))
    config = {"configurable": {"thread_id": "script:demo:en:123"}}
    path = str(tmp_path / "review.sqlite3")
    with sqlite.SqliteSaver.from_conn_string(path) as saver:
        workflow = script_runs.review_graph(saver, product, brand, lambda: write(product, brand, model))
        result = workflow.invoke({"lang": "en", "product_fingerprint": script_runs.product_fingerprint(product, brand)}, config)
        assert result["status"] == "needs_review"
        assert workflow.get_state(config).next == ("human_review",)
    calls = model.call_count
    assert calls
    product.price = "500"
    check = Mock(wraps=fact_check.check_script)
    monkeypatch.setattr(fact_check, "check_script", check)
    rows[0]["vo"] = "Save 37% today"
    with sqlite.SqliteSaver.from_conn_string(path) as saver:
        workflow = script_runs.review_graph(saver, product, brand)
        result = workflow.invoke(Command(resume=rows), config)
        assert result["segments"] == rows and result["status"] == "approved"
        assert "changed" in result["notice"] and result["fact_issues"]
        check.assert_called_once()
        assert model.call_count == calls
        saver.delete_thread(config["configurable"]["thread_id"])
        assert saver.get(config) is None


def wait_review(client, response):
    import time
    assert response.status_code == 303
    assert response.location.startswith("/script-runs/")
    for _ in range(200):
        page = client.get(response.location)
        assert page.status_code == 200
        if not page.headers.get("Refresh"):
            assert b'needs_review' in page.data, page.data[-2500:]
            return response.location.split("/")[-1], page
        time.sleep(.05)
    pytest.fail("Script did not finish")


@pytest.mark.parametrize("variants", [False, True])
def test_js_off_review_and_render_metadata(reviews, project, client, app, monkeypatch, variants):
    from reelfactory import script_runs
    from reelfactory.pipeline import build
    url = "/products/test-rack/"
    response = client.post(url + ("script/variants" if variants else "script"), data={"lang": "en"})
    batch, page = wait_review(client, response)
    assert b'name="ver0_seg_vo_en"' in page.data and b'Approve and continue' in page.data
    assert b'<form method="post" action="/products/test-rack/script/pick">' in page.data
    original = reviews.group(batch)
    assert len(original) == (3 if variants else 1)
    idx = "1" if variants else "0"
    key = original[int(idx)]["id"]
    brand = project / "brand.yaml"
    brand.write_text(brand.read_text("utf8") + "\ncity: New City\n", encoding="utf8")
    picked = client.post(url + "script/pick", data={
        "review_batch": batch, "lang": "en", "pick_en": idx,
        f"ver{idx}_seg_vo_en": "Edited words 37%", f"ver{idx}_seg_photo_en": "2.jpg"})
    assert picked.status_code == 200
    assert b"Edited words" in picked.data and b"changed while" in picked.data
    assert f'name="run_id_en" value="{key}"'.encode() in picked.data
    for row in reviews.group(batch):
        assert row["status"] == ("approved" if row["id"] == key else "discarded")
    assert b"Edited words" in client.get(response.location).data
    render = Mock(return_value=[])
    monkeypatch.setattr(build, "build_one", render)
    queue = Mock()
    app.extensions["render_queue"] = queue
    for stage in ("active", "missing", "expired"):
        if stage == "missing":
            from langgraph.checkpoint.sqlite import SqliteSaver
            with reviews.connection() as db:
                SqliteSaver(db).delete_thread(original[int(idx)]["thread"])
        if stage == "expired":
            with reviews.connection() as db:
                db.execute("UPDATE script_runs SET created = created - ?", (script_runs.RETENTION + 1,))
            reviews.cleanup_expired()
            assert client.get(response.location).status_code == 404
            assert_empty(reviews)
        data = {"run_id": key, "lang": "en", "seg_vo_en": "Final posted words", "seg_photo_en": "1.jpg"}
        assert client.post(url + "build", data=data).status_code == 200
        assert render.call_args.kwargs["segments"][0].vo == "Final posted words"
        assert render.call_args.args[5].run_id == (key if stage == "active" else None)
        assert client.post(url + "queue", data=data).status_code == 200
        run = queue.enqueue.call_args.args[-1][0]
        assert run["segments"][0]["vo"] == "Final posted words"
        assert run.get("run_id") == (key if stage == "active" else None)


def assert_empty(reviews):
    with reviews.connection() as db:
        for table in ("checkpoints", "writes", "script_runs"):
            assert not db.execute(f"SELECT 1 FROM {table}").fetchone()


def test_delete_product_clears_review_even_when_disabled(reviews, client, monkeypatch):
    batch, _ = wait_review(client, client.post("/products/test-rack/script", data={"lang": "en"}))
    assert reviews.group(batch)
    monkeypatch.delenv("REELFACTORY_SCRIPT_GRAPH")
    assert client.post("/products/test-rack/delete", data={"confirm_slug": "test-rack"}).status_code in (302, 303)
    assert_empty(reviews)


def test_serial_worker_and_failed_rewrite_preserves_draft(reviews, client, monkeypatch):
    import threading
    from reelfactory.scripting import service
    from reelfactory.script import Segment
    entered, release = threading.Event(), threading.Event()
    calls = []

    def write_one(*args):
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            assert release.wait(10)
            raise RuntimeError("https://private.invalid/provider")
        return [Segment("hook", "New script", "New")]

    monkeypatch.setattr(service, "build_segments", write_one)
    data = {"lang": "en", "seg_vo_en": "My draft", "seg_photo_en": "1.jpg"}
    first = client.post("/products/test-rack/script", data=data)
    try:
        assert entered.wait(5)
        page = client.get(first.location)
        assert page.headers["Refresh"] == "2" and b'data-status="running"' in page.data
        assert b"<textarea" not in page.data
        second = client.post("/products/test-rack/script", data=data)
        assert len(calls) == 1
    finally:
        release.set()
    wait_review(client, second)
    failed = client.get(first.location)
    assert b'data-status="failed"' in failed.data and b"My draft" in failed.data
    assert b"Return to my previous draft" in failed.data
    assert b"private.invalid" not in reviews.path.read_bytes()
    assert second.location.encode() in client.get("/products/test-rack/build").data


def test_photo_fingerprint_and_unsafe_slug(reviews, project):
    from reelfactory.config import Brand, Product, write_yaml
    from reelfactory.script_runs import product_fingerprint
    product = Product.load(project / "products" / "test-rack")
    brand = Brand()
    before = product_fingerprint(product, brand)
    write_yaml(product.dir / "photo_analysis.yaml", {"group_summary": "Blue rack"})
    assert product_fingerprint(product, brand) != before
    product.slug = "../test-rack"
    with pytest.raises(ValueError, match="Invalid product"):
        reviews.start(product, brand, "template", {}, [])


def test_web_without_flag_uses_synchronous_writer(reviews, client, monkeypatch):
    monkeypatch.delenv("REELFACTORY_SCRIPT_GRAPH")
    response = client.post("/products/test-rack/script", data={"lang": "en"})
    assert response.status_code == 200 and b'name="seg_vo_en"' in response.data
    assert not reviews.path.exists()


def test_checkpoint_database_upgrade(reviews):
    import sqlite3
    reviews.path.parent.mkdir(parents=True)
    with sqlite3.connect(reviews.path) as db:
        db.execute("""CREATE TABLE script_runs (
            id TEXT PRIMARY KEY, batch TEXT, slug TEXT, lang TEXT, variant INTEGER,
            thread TEXT UNIQUE, created REAL, status TEXT, settings TEXT, photos TEXT)""")
        import time
        for idx, status in enumerate(("running", "needs_review")):
            db.execute("INSERT INTO script_runs VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (str(idx) * 32, "0" * 32, "test-rack", "en", idx, str(idx), time.time(), status, "{}", "[]"))
    db.close()
    reviews.startup()
    with reviews.connection() as db:
        rows = db.execute("SELECT status, error FROM script_runs ORDER BY id").fetchall()
    assert rows[0]["status"] == "failed" and "restarted" in rows[0]["error"]
    assert tuple(rows[1]) == ("needs_review", None)


def interrupt_run(reviews, key):
    """Leave a row exactly as a killed process does: running, its lease unlocked."""
    lease = "f" * 32
    (reviews.path.parent / f".script-worker-{lease}.lock").write_bytes(b"0")
    with reviews.connection() as db:
        db.execute("UPDATE script_runs SET status='running', lease=? WHERE id=?", (lease, key))
    return lease


def restart(project):
    from conftest import CSRFClient
    from reelfactory.web.app import create_app
    app = create_app(project / "brand.yaml", project / "products", project / "out")
    app.config.update(TESTING=True)
    app.test_client_class = CSRFClient
    return app.test_client()


def test_restart_recovers_interrupted_batch_and_finished_drafts_can_be_approved(reviews, project, client):
    response = client.post("/products/test-rack/script/variants",
                           data={"lang": "en", "seg_vo_en": "My posted words", "seg_photo_en": "1.jpg"})
    batch, _ = wait_review(client, response)
    keys = [row["id"] for row in reviews.group(batch)]
    lease = interrupt_run(reviews, keys[1])
    client = restart(project)
    with reviews.connection() as db:
        assert [r["status"] for r in db.execute("SELECT status FROM script_runs ORDER BY rowid")] == [
            "needs_review", "failed", "needs_review"]
    assert not (reviews.path.parent / f".script-worker-{lease}.lock").exists()
    page = client.get(response.location)
    assert "Refresh" not in page.headers
    assert b"closed or restarted" in page.data and b"Some drafts were not finished" in page.data
    assert b"Return to my previous draft" in page.data and b"My posted words" in page.data
    assert b"Approve and continue" in page.data
    picked = client.post("/products/test-rack/script/pick", data={
        "review_batch": batch, "lang": "en", "pick_en": "2", "ver2_seg_vo_en": "Chosen words", "ver2_seg_photo_en": "1.jpg"})
    assert picked.status_code == 200 and f'name="run_id_en" value="{keys[2]}"'.encode() in picked.data
    assert [row["status"] for row in reviews.group(batch)] == ["discarded", "failed", "approved"]


def test_writer_failure_in_one_language_does_not_block_the_other(reviews, client, monkeypatch):
    from reelfactory.script import Segment
    from reelfactory.scripting import service

    def write_one(product, brand, lang, args):
        if lang == "en":
            raise RuntimeError("offline")
        return [Segment("hook", "नई स्क्रिप्ट", "नया")]

    monkeypatch.setattr(service, "build_segments", write_one)
    batch, page = wait_review(client, client.post("/products/test-rack/script", data={"lang": ["hi", "en"]}))
    assert b'data-status="failed"' in page.data and b"Check your writer settings" in page.data
    picked = client.post("/products/test-rack/script/pick", data={
        "review_batch": batch, "lang": "hi", "pick_hi": "0", "ver0_seg_vo_hi": "नई स्क्रिप्ट"})
    assert picked.status_code == 200 and b'name="run_id_hi"' in picked.data
    assert {row["lang"]: row["status"] for row in reviews.group(batch)} == {"hi": "approved", "en": "failed"}


def test_slow_model_call_blocks_nothing(reviews, project, client, monkeypatch, photos):
    import threading
    import time
    from conftest import PRODUCT, make_product
    from reelfactory import script_runs
    from reelfactory.script import Segment
    from reelfactory.scripting import service
    from reelfactory.storage import file_lock
    make_product(project, "other-rack", PRODUCT, photos, 1)
    ready, _ = wait_review(client, client.post("/products/test-rack/script", data={"lang": "en"}))
    entered, release = threading.Event(), threading.Event()

    def write_one(*args):
        entered.set()
        assert release.wait(30)
        return [Segment("hook", "Late script", "Late")]

    monkeypatch.setattr(service, "build_segments", write_one)
    slow = client.post("/products/test-rack/script", data={
        "lang": "en", "seg_vo_en": "My posted words", "seg_photo_en": "1.jpg"})
    results = {}

    def others():
        with file_lock(reviews.path):
            results["lock"] = True
        # A second app on the same workspace must not take the live draft.
        script_runs.ScriptRuns(project).startup()
        other = restart(project)
        results["running"] = other.get(slow.location)
        results["pick"] = other.post("/products/test-rack/script/pick", data={
            "review_batch": ready, "lang": "en", "pick_en": "0", "ver0_seg_vo_en": "Ready words"})
        results["delete"] = other.post("/products/other-rack/delete", data={"confirm_slug": "other-rack"})
        results["delete_active"] = other.post("/products/test-rack/delete", data={"confirm_slug": "test-rack"})

    try:
        assert entered.wait(10)
        thread = threading.Thread(target=others, daemon=True)
        thread.start()
        thread.join(20)
        assert not thread.is_alive(), f"Blocked by the model call after {list(results)}"
    finally:
        release.set()
    page = results["running"].data
    assert b'data-status="running"' in page
    assert b"Return to my previous draft" in page and b"My posted words" in page
    assert b'name="run_id_en"' in results["pick"].data
    assert results["delete"].status_code in (302, 303) and results["delete_active"].status_code in (302, 303)
    assert not (project / "products" / "other-rack").exists()
    # The draft of the deleted product finishes without bringing its text back.
    for _ in range(200):
        if reviews.path.resolve() not in script_runs._workers:
            break
        time.sleep(.05)
    else:
        pytest.fail("Worker did not stop")
    assert_empty(reviews)
    assert not list(reviews.path.parent.glob(".script-worker-*"))


@pytest.mark.parametrize("enabled", [True, False])
def test_corrupt_checkpoint_database_does_not_stop_the_app(reviews, project, monkeypatch, enabled):
    reviews.path.parent.mkdir(parents=True, exist_ok=True)
    corrupt = b"This is not a SQLite database. " * 200
    reviews.path.write_bytes(corrupt)
    if not enabled:
        monkeypatch.delenv("REELFACTORY_SCRIPT_GRAPH")
    client = restart(project)
    assert client.get("/").status_code == 200
    assert client.get("/products/test-rack/build").status_code == 200
    assert client.get("/script-runs/" + "a" * 32).status_code == 404
    written = client.post("/products/test-rack/script", data={
        "lang": "en", "seg_vo_en": "My posted words", "seg_photo_en": "1.jpg"})
    assert written.status_code == 200
    if enabled:
        assert b"could not be opened" in written.data and b"My posted words" in written.data
        picked = client.post("/products/test-rack/script/pick", data={
            "review_batch": "a" * 32, "lang": "en", "pick_en": "0", "ver0_seg_vo_en": "Picked words"})
        assert picked.status_code == 200 and b"Picked words" in picked.data
        assert b"could not be opened" in picked.data
    assert client.post("/products/test-rack/delete", data={"confirm_slug": "test-rack"}).status_code in (302, 303)
    assert not (project / "products" / "test-rack").exists()
    assert reviews.path.read_bytes() == corrupt
