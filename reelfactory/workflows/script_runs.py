"""Local review checkpoints. Only the worker owns provider closures."""
from collections import deque
from contextlib import closing, contextmanager
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import TypedDict
from uuid import uuid4

from ..domain import fact_check
from ..observability import redaction
from ..providers.vision import photo_analysis
from ..storage import file_lock

_workers = {}
_worker_lock = threading.Lock()
RETENTION = 14 * 86400
CHANGED = "Product, brand or photo facts changed while you were reviewing. We checked your edited words again."


def enabled():
    if os.getenv("REELFACTORY_SCRIPT_GRAPH") != "1":
        return False
    try:
        from .script_graph import tracing_context
        from langgraph.checkpoint.sqlite import SqliteSaver
        from langgraph.types import Command, interrupt
    except ImportError:
        return False
    return True


def _checkpoint_text(text, secrets):
    # Keep spoken phone numbers and prices intact. Exclude credentials, remote
    # endpoints and embedded media even if a writer echoes them in its response.
    for secret in secrets:
        text = text.replace(secret, "[redacted]")
    return re.sub(r"(?i)\b(?:(?:https?|file|ftp)://|data:image/|Bearer\s+|(?:sk-|AIza)[a-z0-9_-]{16,})\S*",
                  "[redacted]", text)


def _safe_rows(rows, secrets):
    return [{k: _checkpoint_text(v, secrets) for k, v in asdict(row).items()} for row in rows]


def product_fingerprint(product, brand):
    analysis = photo_analysis.status(product.dir, [p.name for p in product.photos])
    facts = [asdict(product), asdict(brand), analysis["fresh"], analysis["group_summary"], analysis["photos"]]
    return hashlib.sha256(json.dumps(facts, sort_keys=True, default=str).encode()).hexdigest()


class ReviewState(TypedDict, total=False):
    run_id: str
    product_slug: str
    product_fingerprint: str
    lang: str
    writer: str
    steer: str
    segments: list[dict]
    fact_issues: list[dict]
    trace_id: str | None
    notice: str
    status: str


def review_graph(saver, product, brand, draft=None):
    """The inner writer owns all retries and repairs. Only checkpoint finished copy."""
    from langgraph.graph import START, END, StateGraph
    from langgraph.types import interrupt

    secrets = redaction.configured_secrets(product.dir.parent.parent / ".env")

    def generate(state):
        try:
            rows = draft()
        except Exception:
            # LangGraph persists node errors, including raw provider messages.
            raise ValueError("The writer could not finish the draft.") from None
        return {"segments": _safe_rows(rows, secrets), "trace_id": getattr(rows, "trace_id", None)}

    def check(state):
        report = fact_check.check_script(product, brand, state["segments"], state["lang"])
        issues = [{key: _checkpoint_text(value, secrets) if isinstance(value, str) else value
                   for key, value in issue.items()} for issue in report["issues"]]
        return {"fact_issues": issues, "status": "needs_review"}

    def human_review(state):
        edits = interrupt("Review script")
        current = product_fingerprint(product, brand)
        changed = current != state["product_fingerprint"]
        update = {"segments": edits, "product_fingerprint": current, "notice": CHANGED if changed else ""}
        if changed or state["segments"] != edits:
            update.update(check({**state, **update}))
        return update

    def finalize(state):
        return {"status": "approved"}

    graph = StateGraph(ReviewState)
    graph.add_node(generate)
    graph.add_node("fact_check", check)
    graph.add_node(human_review)
    graph.add_node(finalize)
    graph.add_edge(START, "generate")
    graph.add_edge("generate", "fact_check")
    graph.add_edge("fact_check", "human_review")
    graph.add_edge("human_review", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=saver)


def _config(row):
    return {"configurable": {"thread_id": row["thread"]}}


class ScriptRuns:
    def __init__(self, root):
        self.path = Path(root) / "workflows" / "checkpoints.sqlite3"

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=15, check_same_thread=False)) as db:
            db.row_factory = sqlite3.Row
            db.execute("""CREATE TABLE IF NOT EXISTS script_runs (
                id TEXT PRIMARY KEY, batch TEXT, slug TEXT, lang TEXT, variant INTEGER,
                thread TEXT UNIQUE, created REAL, status TEXT, settings TEXT, photos TEXT)""")
            with db:
                yield db

    def _delete(self, where, value):
        if not self.path.exists():
            return
        with file_lock(self.path), self.connection() as db:
            # Also works after uninstalling the optional packages.
            for table in ("writes", "checkpoints"):
                if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                    db.execute(f"DELETE FROM {table} WHERE thread_id IN "
                               f"(SELECT thread FROM script_runs WHERE {where})", (value,))
            db.execute(f"DELETE FROM script_runs WHERE {where}", (value,))

    def cleanup_expired(self):
        if self.path.exists():
            cutoff = time.time() - RETENTION
            with self.connection() as db:
                expired = db.execute("SELECT 1 FROM script_runs WHERE created < ?", (cutoff,)).fetchone()
            if expired:
                self._delete("created < ?", cutoff)

    def delete_product(self, slug):
        self._delete("slug = ?", slug)

    def start(self, product, brand, writer, settings, drafts):
        slug = product.slug
        if (not re.fullmatch(r"[a-z0-9]+(?:-+[a-z0-9]+)*", slug)
                or re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", slug)
                or product.dir.resolve().name != slug):
            raise ValueError("Invalid product name.")
        self.cleanup_expired()
        secrets = redaction.configured_secrets(self.path.parent.parent / ".env")
        settings = {key: [_checkpoint_text(value, secrets) for value in values] for key, values in settings.items()}
        batch = uuid4().hex
        created = time.time()
        work = []
        with self.connection() as db:
            for lang, variant, photos, draft in drafts:
                if lang not in ("hi", "en"):
                    raise ValueError("Invalid script language.")
                key = uuid4().hex if work else batch
                thread = f"script:{slug}:{lang}:{key}"
                db.execute("INSERT INTO script_runs VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (key, batch, slug, lang, variant, thread, created, "running",
                            json.dumps(settings), json.dumps(photos)))
                work.append((key, draft))
        # One short-lived FIFO consumer per workspace in this process. The
        # file lock also serializes writers in separate desktop/server processes.
        path = self.path.resolve()
        with _worker_lock:
            if path not in _workers:
                _workers[path] = deque()
                threading.Thread(target=self._consume, args=(path,), daemon=True).start()
            _workers[path].append((product, brand, writer, settings, work))
        return batch

    def _consume(self, path):
        while True:
            with _worker_lock:
                if not _workers[path]:
                    del _workers[path]
                    return
                args = _workers[path].popleft()
            self._run(*args)

    def _run(self, product, brand, writer, settings, work):
        from .script_graph import tracing_context
        from langgraph.checkpoint.sqlite import SqliteSaver
        for key, draft in work:
            try:
                with file_lock(self.path), self.connection() as db, tracing_context(enabled=False):
                    row = db.execute("SELECT * FROM script_runs WHERE id=?", (key,)).fetchone()
                    if not row:
                        continue
                    graph = review_graph(SqliteSaver(db), product, brand, draft)
                    graph.invoke(dict(run_id=key, product_slug=product.slug, lang=row["lang"],
                                      product_fingerprint=product_fingerprint(product, brand),
                                      writer=writer, steer=settings.get("steer", [""])[0],
                                      status="running"), _config(row))
                    db.execute("UPDATE script_runs SET status='needs_review' WHERE id=?", (key,))
            except Exception:
                # Provider errors can include credentials or endpoints.
                with self.connection() as db:
                    db.execute("UPDATE script_runs SET status='failed' WHERE id=?", (key,))

    def latest(self, slug):
        if self.path.exists():
            with self.connection() as db:
                row = db.execute("""SELECT batch FROM script_runs WHERE slug=? AND created>=?
                    ORDER BY created DESC LIMIT 1""", (slug, time.time() - RETENTION)).fetchone()
                if row:
                    return row["batch"]

    def group(self, key):
        if not self.path.exists() or not re.fullmatch("[a-f0-9]{32}", key):
            return []
        self.cleanup_expired()
        from langgraph.checkpoint.sqlite import SqliteSaver
        with self.connection() as db:
            saver = SqliteSaver(db)
            rows = db.execute("""SELECT * FROM script_runs WHERE batch =
                (SELECT batch FROM script_runs WHERE id=?) ORDER BY rowid""", (key,)).fetchall()
            result = []
            for row in rows:
                state = {}
                if row["status"] in ("approved", "needs_review"):
                    checkpoint = saver.get(_config(row))
                    if checkpoint:
                        state = checkpoint["channel_values"]
                    else:
                        row = {**row, "status": "failed"}
                result.append({**state, **dict(row), "settings": json.loads(row["settings"]),
                               "photos": json.loads(row["photos"])})
            return result

    def approve(self, key, product, brand, selected):
        from .script_graph import tracing_context
        from langgraph.checkpoint.sqlite import SqliteSaver
        from langgraph.types import Command
        self.cleanup_expired()
        approved = []
        with file_lock(self.path), self.connection() as db, tracing_context(enabled=False):
            rows = db.execute("SELECT * FROM script_runs WHERE batch=? AND slug=?", (key, product.slug)).fetchall()
            options = {(r["lang"], str(r["variant"])): r for r in rows if r["status"] == "needs_review"}
            if (not selected or not selected.keys() <= options.keys()
                    or {lang for lang, _ in selected} != {lang for lang, _ in options}
                    or any(r["status"] == "running" for r in rows)):
                raise ValueError("This review is no longer available. Your posted words are still editable.")
            saver = SqliteSaver(db)
            if any(not saver.get(_config(options[choice])) for choice in selected):
                raise ValueError("This checkpoint is missing. Your posted words are still editable.")
            graph = review_graph(saver, product, brand)
            secrets = redaction.configured_secrets(self.path.parent.parent / ".env")
            for choice, (segments, photos) in selected.items():
                row = options[choice]
                state = graph.invoke(Command(resume=_safe_rows(segments, secrets)), _config(row))
                db.execute("UPDATE script_runs SET status='approved', photos=? WHERE id=?",
                           (json.dumps(photos), row["id"]))
                approved.append(state)
            db.execute("UPDATE script_runs SET status='discarded' WHERE batch=? AND status='needs_review'", (key,))
        return approved

    def valid_id(self, key, slug, lang):
        if not key or not self.path.exists() or not re.fullmatch("[a-f0-9]{32}", key):
            return None
        try:
            with self.connection() as db:
                row = db.execute("""SELECT id FROM script_runs WHERE id=? AND slug=? AND lang=?
                    AND created>=? AND status='approved' AND EXISTS (
                        SELECT 1 FROM checkpoints WHERE thread_id=script_runs.thread)""",
                    (key, slug, lang, time.time() - RETENTION)).fetchone()
                return row["id"] if row else None
        except (sqlite3.Error, OSError):
            return None
