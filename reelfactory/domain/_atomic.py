"""Atomic replacement used when serializing local project data."""
import os
from pathlib import Path
import tempfile
import time


def atomic_text(path, text):
    path = Path(path)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix="." + path.name + "-", delete=False) as stream:
            temp = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        # Windows can briefly deny replacement while a reader or another
        # replacement holds the destination. Keep the complete temp file and
        # retry; never truncate the old destination to work around the lock.
        for attempt in range(10):
            try:
                os.replace(temp, path)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 9:
                    raise
                time.sleep(0.02 * (attempt + 1))
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
