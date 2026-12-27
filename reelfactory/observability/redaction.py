"""Shared redaction for local diagnostics and optional telemetry exports."""
import os
from pathlib import Path
import re
from urllib.parse import quote

from ..domain import dotenv

# Replacing a shorter value everywhere would corrupt ordinary text: a KEY
# setting of "1" must not turn "Rs 1,499" into "Rs [REDACTED],499".
MIN_SECRET_LENGTH = 4


def configured_secrets(*env_paths: Path) -> tuple[str, ...]:
    pairs = list(os.environ.items())
    for path in set(env_paths):
        try:
            pairs.extend(dotenv.entries(dotenv.read_env(path)))
        except (OSError, UnicodeError):
            pass
    secrets = set()
    for name, value in pairs:
        if len(value.strip()) >= MIN_SECRET_LENGTH and re.search(r"KEY|TOKEN|SECRET|PASSWORD", name, re.I):
            secrets.add(value)
            secrets.add(quote(value, safe=""))
            secrets.update(part for part in re.split(r"[,;\s]+", value) if len(part) >= 8)
    return tuple(sorted(secrets, key=lambda part: (-len(part), part)))


_POSIX_PATH = re.compile(r"""(?<![\w:/])/(?:[^/\s"'<>]+/)+[^"'<>|\s,;]+""")
_MEDIA_FILENAME = re.compile(r"(?i)(?<![\w.])[\w.-]+\.(?:png|jpe?g|webp|mp4|wav|mp3)\b")
_PATTERNS = (
    r"(?i)\b(?:https?|file|ftp)://[^\s<>\"']+",
    r"""(?i)(?:[A-Z]:[\\/]|\\\\)[^"'<>|\r\n,;]+""",
    r"""(?i)\b(?:[\w.-]+[\\/])+[\w.-]+\.(?:png|jpe?g|webp|mp4|wav|mp3|yaml|json|txt|py)\b""",
    r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+",
    r"\b(?:sk[_-]|pk[_-]|rcai-|AIza)[A-Za-z0-9_-]{16,}",
    r"(?<![\w:])(?!(?:\d{4}-\d{2}-\d{2}|\d{2}:\d{2}:\d{2})\b)\+?(?:\d[ ().-]*){8,}\d(?![\w:])",
    r"(?i)\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b",
    r"(?i)\bdata:(?:image|audio|video)/[a-z0-9.+-]+;base64,[a-z0-9+/=_-]+",
    r"(?<![\w])[A-Za-z0-9+/]{80,}={0,2}(?![\w])",
    r"(?im)\b(?:address|street address|shipping address|पता)\s*:[^\r\n]+",
    r"""(?i)\b\d{1,7}\s+(?:[\w.'-]+\s+){1,6}(?:street|st|road|rd|avenue|ave|lane|ln|boulevard|blvd|drive|dr)\b\.?""",
    r"""(?i)(?:postiz[\s_-]+)?(?:account|integration)[\s_-]+id\s*["']?\s*[:=]\s*["']?[\w-]+""",
)


def redact(text: str, secrets: tuple[str, ...] = (), *, preserve_route=False, media_filenames=False) -> str:
    for secret in secrets:
        if len(secret.strip()) >= MIN_SECRET_LENGTH:
            text = text.replace(secret, "[REDACTED]")
    text = re.sub(r"(?i)([?&](?:key|api_key|token)=)[^&\s]+", r"\1[REDACTED]", text)
    for pattern in _PATTERNS:
        text = re.sub(pattern, "[REDACTED]", text)
    if media_filenames:
        text = _MEDIA_FILENAME.sub("[REDACTED]", text)
    return _POSIX_PATH.sub(lambda match: match[0] if preserve_route and
                           text[max(0, match.start() - 6):match.start()] == "route=" else "[REDACTED]", text)
