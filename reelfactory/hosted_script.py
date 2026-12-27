"""Inception script writer using the shared advertising brief."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import time
import requests

from . import ad_prompt, local_llm, telemetry
from .llm import Capabilities, LLMRequest, LLMResult, Usage, completed, observed_completion

PROVIDERS = {
    "inception": ("Inception", "https://api.inceptionlabs.ai/v1", "mercury-2.5"),
}


class HostedScriptError(RuntimeError):
    pass


def setting(provider, suffix, default="", root: Path | None = None):
    name = f"{provider.upper()}_{suffix}"
    return os.environ.get(name) or local_llm._load_dotenv({name.lower()}, root) or default


def resolve_key(provider, root: Path | None = None):
    key = setting(provider, "API_KEY", root=root)
    if not key:
        raise HostedScriptError(f"Set {provider.upper()}_API_KEY in .env to use {PROVIDERS[provider][0]}.")
    return key


@dataclass
class _CompletionMetadata:
    usage: Usage = Usage()
    finish_reason: str = ""


class InceptionClient:
    capabilities = Capabilities(("en",), "json_object")

    def __init__(self, root: Path | None = None):
        self.root = root
        self.model = setting("inception", "MODEL", PROVIDERS["inception"][2], root)

    @observed_completion("inception")
    def complete(self, request: LLMRequest) -> LLMResult:
        if request.images:
            raise HostedScriptError("Inception accepts text input only.")
        if request.schema is not None:
            raise HostedScriptError("Inception accepts JSON object output without a JSON schema.")
        metadata = _CompletionMetadata()
        started = time.monotonic()
        text = completion("inception", request.prompt, root=self.root, model=self.model,
                          temperature=request.temperature, metadata=metadata)
        return completed(text, "inception", self.model, metadata.usage, started, metadata.finish_reason)


@telemetry.traced('Inception API request')
def completion(provider: str, prompt: str, *, root: Path | None = None, model: str | None = None,
               temperature: float = 0.75, metadata: _CompletionMetadata | None = None) -> str:
    started = time.monotonic()
    label, base, default_model = PROVIDERS[provider]
    key = resolve_key(provider, root)
    model = model or setting(provider, "MODEL", default_model, root)
    url = setting(provider, "BASE_URL", base, root).rstrip("/") + "/chat/completions"
    payload = {
        "model": model, "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature, "max_tokens": 4096,
        "response_format": {"type": "json_object"},
    }
    for attempt in range(3):
        telemetry.event('Inception attempt', attempt=attempt + 1)
        try:
            response = requests.post(url, headers={"Authorization": f"Bearer {key}"},
                                     json=payload, timeout=120, allow_redirects=False)
        except requests.RequestException:
            telemetry.event('Inception connection error', attempt=attempt + 1)
            if attempt < 2:
                time.sleep(attempt + 1)
                continue
            raise HostedScriptError(f"Could not reach {label}. Check your connection and {provider.upper()}_BASE_URL.") from None
        telemetry.event('Inception response', attempt=attempt + 1, http_status=response.status_code)
        if response.status_code in (500, 502, 503, 504) and attempt < 2:
            time.sleep(attempt + 1)
            continue
        if response.status_code != 200:
            hints = {
                400: "Check the model name and request settings.",
                401: "The API key was rejected. Check the key in .env.",
                403: "The account does not have access to this model.",
                402: "Check the account's available credits or billing.",
                404: "Check the model name and API base URL in .env.",
                429: "Rate limit or quota reached. Check the account limits and retry later.",
            }
            # Never include raw provider responses or request headers in errors.
            raise HostedScriptError(f"{label} request failed (HTTP {response.status_code}). "
                                    + hints.get(response.status_code, "Try again later."))
        try:
            result = response.json()
            choice = result["choices"][0]
            content = choice["message"]["content"]
            if choice.get("finish_reason") == "length":
                completed("", provider, model, Usage.from_openai(result), started, "length")
                raise HostedScriptError(f"{label} reached its output limit. Shorten the brief or use fewer products.")
            if not isinstance(content, str) or not content.strip():
                raise ValueError("empty content")
            usage = Usage.from_openai(result)
            reason = choice.get("finish_reason") or ""
            if metadata is None:
                completed(content, provider, model, usage, started, reason)
            else:
                metadata.usage = usage
                metadata.finish_reason = reason
            return content
        except (ValueError, KeyError, IndexError, TypeError):
            raise HostedScriptError(f"{label} returned no usable script text. Please retry.") from None


def build(product, brand, lang, provider, steer="", root: Path | None = None):
    override = ad_prompt.writer_override(product, lang)
    if override:
        return override
    if provider not in PROVIDERS:
        raise KeyError(provider)
    if lang == "hi":
        raise HostedScriptError(
            "Inception Hindi writing did not pass our language-quality checks. "
            "Choose Gemini or a Hindi-capable Local model for this script. "
            "Inception is available for English scripts. Your existing draft is unchanged."
        )
    usps = ad_prompt.selling_points(product, lang)
    client = InceptionClient(root)
    return ad_prompt.write_with_length_retry(
        product, brand, lang, usps, steer,
        lambda prompt: client.complete(LLMRequest(prompt, temperature=0.75)).text, error_cls=HostedScriptError,
    )
