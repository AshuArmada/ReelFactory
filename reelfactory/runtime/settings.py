"""Read workspace .env files without changing the process environment."""
from collections.abc import Iterable, Iterator, Set
import os
from pathlib import Path
from urllib.parse import urlsplit

from . import paths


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


def dotenv_value(names: Set[str], root: Path | None = None, *, last: bool = False) -> str | None:
    """Provider keys use the first nonempty alias. Social settings allow later clears."""
    path = (root if root is not None else paths.default_workspace()) / ".env"
    try:
        pairs = entries(read_env(path))
    except OSError:
        if last:
            raise  # Do not fall back to a cloud URL on an unreadable social configuration.
        return None
    return lookup(pairs, names, last=last)


def workspace_value(name: str, root: Path | None = None, *, default: str = "") -> str:
    if name in os.environ:
        return os.environ[name].strip()
    value = dotenv_value({name.lower()}, root, last=True)
    return value.strip() if value is not None else default


def configured_value(name: str, pairs: Iterable[tuple[str, str]]) -> str:
    """Read a setting from a preloaded .env snapshot, with environment precedence."""
    return os.environ.get(name, lookup(pairs, {name.lower()}, last=True) or "").strip()


LANGFUSE_FIELDS = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL")


def langfuse_values(env_path: Path) -> tuple[str, str, str]:
    pairs = list(entries(read_env(env_path)))
    public, secret, url = (configured_value(name, pairs) for name in LANGFUSE_FIELDS)
    return public, secret, url


def langfuse_url(value: str) -> str:
    """Validate the explicit destination before sending Langfuse credentials."""
    message = "Enter an HTTPS URL without credentials, or an HTTP URL for a local server."
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError(message) from None
    if (not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.scheme not in {"http", "https"}
            or port == 0
            or any(c.isspace() or ord(c) < 32 for c in value)
            or "\\" in value
            or (parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"})):
        raise ValueError(message)
    return value.rstrip("/")
