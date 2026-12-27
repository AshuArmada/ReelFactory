"""Script LLM port and metadata shared by the existing HTTP adapters."""
from __future__ import annotations

from dataclasses import dataclass
from functools import wraps
import re
import time
from typing import Protocol

from ...observability import telemetry


@dataclass(frozen=True)
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None

    @classmethod
    def from_gemini(cls, response: dict) -> Usage:
        usage = response.get("usageMetadata")
        return cls(_count(usage, "promptTokenCount"), _count(usage, "candidatesTokenCount"),
                   _count(usage, "thoughtsTokenCount"))

    @classmethod
    def from_openai(cls, response: dict) -> Usage:
        usage = response.get("usage")
        details = usage.get("completion_tokens_details") if isinstance(usage, dict) else None
        return cls(_count(usage, "prompt_tokens"), _count(usage, "completion_tokens"),
                   _count(details, "reasoning_tokens"))


def _count(mapping: object, key: str) -> int | None:
    value = mapping.get(key) if isinstance(mapping, dict) else None
    return value if type(value) is int and value >= 0 else None


@dataclass(frozen=True)
class ImagePart:
    mime_type: str
    data: bytes


@dataclass(frozen=True)
class LLMRequest:
    prompt: str
    schema: dict | None = None
    temperature: float = 0.9
    images: tuple[ImagePart, ...] = ()


@dataclass(frozen=True)
class Capabilities:
    languages: tuple[str, ...]
    schema_style: str
    is_local: bool = False
    vision: bool = False


@dataclass(frozen=True)
class LLMResult:
    text: str
    provider: str
    model: str
    usage: Usage
    latency_ms: int
    finish_reason: str = ""


class LLMClient(Protocol):
    @property
    def capabilities(self) -> Capabilities: ...

    def complete(self, request: LLMRequest) -> LLMResult: ...


_FINISH_REASONS = {
    "stop", "length", "tool_calls", "function_call", "content_filter", "max_tokens",
    "safety", "recitation", "language", "other", "blocklist", "prohibited_content",
    "spii", "malformed_function_call", "unexpected_tool_call", "finish_reason_unspecified",
}


def observed_completion(provider):
    """Measure a logical text completion around all its HTTP attempts."""
    def decorate(complete):
        @wraps(complete)
        def call(client, request):
            from ...domain.models import PROMPT_REVISION
            with telemetry.workspace(client.root), telemetry.generation(
                telemetry.model_generation_name(), provider=provider,
                model=client.model, prompt_revision=PROMPT_REVISION,
            ) as generation:
                generation.content(prompt=request.prompt)
                return complete(client, request)
        return call
    return decorate


def record_usage(usage, finish_reason):
    generation = telemetry.active_generation()
    reason = finish_reason.lower() if isinstance(finish_reason, str) else ""
    safe_reason = reason if reason in _FINISH_REASONS else ("unknown" if reason else "")
    if generation is not None:
        generation.usage(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                         reasoning_tokens=usage.reasoning_tokens)
        generation.finish_reason(safe_reason)
    return safe_reason


def completed(text: str, provider: str, model: str, usage: Usage,
              started: float, finish_reason: object) -> LLMResult:
    reason = finish_reason if isinstance(finish_reason, str) else ""
    result = LLMResult(text, provider, model, usage, int((time.monotonic() - started) * 1000), reason)
    # Model settings can contain local paths or URLs. Only log simple model IDs.
    model_id = re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.:-]{0,95}", model)
    private = re.search(r"(?:\d[.-]?){9}|^(?:sk[-_]|AIza|rcai-)", model, re.I)
    safe_reason = record_usage(usage, reason)
    generation = telemetry.active_generation()
    if generation is not None:
        generation.usage(latency_ms=result.latency_ms)
        generation.content(script=text)
    telemetry.event("LLM completion", provider=provider, model=model if model_id and not private else "unknown",
                    input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                    reasoning_tokens=usage.reasoning_tokens, latency_ms=result.latency_ms,
                    finish_reason=reason if safe_reason != "unknown" else safe_reason)
    return result
