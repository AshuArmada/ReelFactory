"""SQLite record store and file digest utilities."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Store:
    def __init__(self, root, *, folder="growth"):
        self.path = Path(root) / folder / "workspace.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, kind TEXT NOT NULL, data TEXT NOT NULL)")

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def add(self, kind, data):
        data = dict(data, id=uuid.uuid4().hex, created_at=now(), updated_at=now(), revision=1)
        with self.connection() as db:
            db.execute("INSERT INTO records VALUES (?, ?, ?)", (data["id"], kind, json.dumps(data)))
        return data

    def add_once(self, kind, data, *, key):
        """Add a record unless one of this kind already has the same ``data[key]``."""
        data = dict(data, id=uuid.uuid4().hex, created_at=now(), updated_at=now(), revision=1)
        with self.connection() as db:
            # Take the write lock before looking, so simultaneous calls cannot both insert.
            db.execute("BEGIN IMMEDIATE")
            for (raw,) in db.execute("SELECT data FROM records WHERE kind=? ORDER BY rowid DESC", (kind,)):
                existing = json.loads(raw)
                if existing.get(key) == data[key]:
                    return existing
            db.execute("INSERT INTO records VALUES (?, ?, ?)", (data["id"], kind, json.dumps(data)))
        return data

    def get(self, id, kind=None):
        with self.connection() as db:
            row = db.execute("SELECT kind, data FROM records WHERE id=?", (id,)).fetchone()
        if not row or (kind is not None and row[0] != kind):
            raise ValueError("This item no longer exists.")
        return json.loads(row[1])

    def list(self, kind):
        with self.connection() as db:
            rows = db.execute("SELECT data FROM records WHERE kind=? ORDER BY rowid DESC", (kind,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def update(self, id, changes, *, states=None, expected_revision=None):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM records WHERE id=?", (id,)).fetchone()
            if not row:
                raise ValueError("This item no longer exists.")
            data = json.loads(row[0])
            if ((states is not None and data.get("status") not in states)
                    or (expected_revision is not None and data.get("revision", 1) != expected_revision)):
                raise ValueError("This item has changed or is already being processed. Refresh the page.")
            data.update(changes, updated_at=now(), revision=data.get("revision", 1) + 1)
            db.execute("UPDATE records SET data=? WHERE id=?", (json.dumps(data), id))
        return data
