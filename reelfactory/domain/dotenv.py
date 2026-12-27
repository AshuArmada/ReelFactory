"""Parse local dotenv entries without changing process state."""
from collections.abc import Iterable, Iterator, Set
from pathlib import Path


def read_env(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return ""


def entry(line: str) -> tuple[str, str] | None:
    name, sep, value = line.strip().partition("=")
    if not sep or name.startswith("#"):
        return None
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return name.strip().strip("\"'").lower(), value


def entries(text: str) -> Iterator[tuple[str, str]]:
    for line in text.splitlines():
        pair = entry(line)
        if pair is not None:
            yield pair


def lookup(pairs: Iterable[tuple[str, str]], names: Set[str], *, last: bool = False) -> str | None:
    match = None
    for key, value in pairs:
        if key in names:
            if last:
                match = value
            elif value:
                return value
    return match
