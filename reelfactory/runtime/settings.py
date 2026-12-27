"""Read workspace .env files without changing the process environment."""
from collections.abc import Iterable, Set
import os
from pathlib import Path
from urllib.parse import urlsplit

from ..domain.dotenv import entries, entry, lookup, read_env
from . import paths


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


def langfuse_config(root):
    """Resolve the opt-in and validated exporter configuration for a workspace."""
    if workspace_value("REELFACTORY_LANGFUSE", root) != "1":
        return None
    root = Path(root or paths.default_workspace()).resolve()
    public, secret, base = langfuse_values(root / ".env")
    if not (public and secret and base):
        return None
    capture = workspace_value("REELFACTORY_LANGFUSE_CONTENT", root) == "1"
    return root, public, secret, langfuse_url(base), capture
