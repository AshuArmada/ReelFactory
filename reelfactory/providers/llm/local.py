"""Shared HTTP plumbing for calling a local, OpenAI-compatible LLM server.

Connects to models running on the user's own machine -- Ollama
(http://localhost:11434/v1), LM Studio (http://localhost:1234/v1), llama.cpp's
server, etc. No API key is required by default since these servers are local
and unauthenticated; one can still be supplied (some setups gate access with
a dummy token) via LOCAL_LLM_API_KEY, a .env entry, or --local-key.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import requests

from ...observability import telemetry
from ...runtime import paths, settings
from .base import Capabilities, LLMRequest, LLMResult, Usage, completed, observed_completion

DEFAULT_BASE_URL = "http://localhost:11434/v1"  # Ollama's OpenAI-compatible endpoint
DEFAULT_MODEL = "llama3.2:3b"  # small enough for a 4GB laptop GPU
ROOT = paths.default_workspace()

TRANSIENT_STATUS = {500, 502, 503, 504}
MAX_ATTEMPTS = 3

_ENV_KEY_NAMES = {"local_llm_api_key", "local_api_key", "local_llm_key"}
_ENV_BASE_URL_NAMES = {"local_llm_base_url", "local_base_url", "local_llm_url"}


class LocalLLMError(RuntimeError):
    pass


def resolve_base_url(explicit: str | None = None, root: Path | None = None) -> str:
    return (
        explicit
        or os.environ.get("LOCAL_LLM_BASE_URL")
        or _load_dotenv(_ENV_BASE_URL_NAMES, root)
        or DEFAULT_BASE_URL
    )


def resolve_key(explicit: str | None = None, root: Path | None = None) -> str | None:
    """Optional -- returns None (never raises) when no key is configured."""
    return explicit or os.environ.get("LOCAL_LLM_API_KEY") or _load_dotenv(_ENV_KEY_NAMES, root)


def _load_dotenv(names: set, root: Path | None = None) -> str | None:
    return settings.dotenv_value(names, root if root is not None else ROOT)


class LocalLLMClient:
    capabilities = Capabilities(("en", "hi"), "json_schema", is_local=True)

    def __init__(self, model: str = DEFAULT_MODEL, base_url: str | None = None,
                 api_key: str | None = None, root: Path | None = None):
        self.root = root
        self.model = model
        self._url = resolve_base_url(base_url, root)
        self._key = resolve_key(api_key, root)

    @observed_completion("local")
    def complete(self, request: LLMRequest) -> LLMResult:
        if request.images:
            raise LocalLLMError("The local script adapter accepts text input only.")
        response_format = None
        if request.schema is not None:
            response_format = {"type": "json_schema", "json_schema": {
                "name": "reel_script", "strict": True, "schema": request.schema}}
        started = time.monotonic()
        data = chat_completion(self.model, messages=[{"role": "user", "content": request.prompt}],
                               base_url=self._url, api_key=self._key, response_format=response_format,
                               temperature=request.temperature)
        try:
            choice = data["choices"][0]
            text = choice["message"]["content"]
            if not isinstance(text, str):
                raise TypeError("expected text")
        except (KeyError, IndexError, TypeError) as exc:
            raise LocalLLMError(f"The local model returned no usable text. Raw response: {str(data)[:400]}") from exc
        return completed(text, "local", self.model, Usage.from_openai(data), started, choice.get("finish_reason"))


@telemetry.traced('Local model request')
def chat_completion(
    model: str,
    messages: list,
    base_url: str | None = None,
    api_key: str | None = None,
    response_format: dict | None = None,
    temperature: float = 0.9,
    timeout: int = 120,
) -> dict:
    url = f"{(base_url or DEFAULT_BASE_URL).rstrip('/')}/chat/completions"
    payload = {"model": model, "messages": messages, "temperature": temperature}
    if response_format:
        payload["response_format"] = response_format
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    last_exc: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        telemetry.event('Local model attempt', attempt=attempt)
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
        except requests.RequestException as exc:
            last_exc = exc
            telemetry.event('Local connection error', attempt=attempt, error=type(exc).__name__)
            if attempt < MAX_ATTEMPTS:
                time.sleep(1.5 * attempt)
                continue
            raise LocalLLMError(
                f"Could not reach the local model server at {url}: {exc}\n"
                "Is it running? (e.g. 'ollama serve', or start LM Studio's local server)"
            ) from exc

        telemetry.event('Local model response', attempt=attempt, http_status=resp.status_code)
        if resp.status_code in TRANSIENT_STATUS and attempt < MAX_ATTEMPTS:
            time.sleep(1.5 * attempt)
            continue
        if resp.status_code != 200:
            raise LocalLLMError(_friendly_error(resp, model))
        try:
            return resp.json()
        except ValueError as exc:
            raise LocalLLMError(
                f"The local model server returned a response that was not valid JSON: {resp.text[:300]}"
            ) from exc
    raise LocalLLMError(f"Could not reach the local model server after {MAX_ATTEMPTS} attempts: {last_exc}")


def _friendly_error(resp, model: str) -> str:
    try:
        detail = resp.json().get("error", {}).get("message", resp.text[:300])
    except ValueError:
        detail = resp.text[:300]
    if resp.status_code == 404:
        return (
            f"Local model server error (HTTP 404): {detail}. "
            f"Is '{model}' pulled/loaded? (e.g. 'ollama pull {model}')"
        )
    if resp.status_code in (401, 403):
        return f"Local model server rejected the request (HTTP {resp.status_code}): {detail}"
    return f"Local model server error (HTTP {resp.status_code}): {detail}"
