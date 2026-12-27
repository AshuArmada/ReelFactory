"""Opt-in Langfuse observer. Build and redact a small export contract here."""
import atexit
from contextvars import ContextVar
from datetime import datetime
import hmac
from math import isfinite
from pathlib import Path
import re
from threading import Lock, Thread
from time import monotonic

from ..runtime import paths, settings
from .redaction import configured_secrets, redact

_NAMES = {
    "script.write", "draft", "format_retry", "instruction_retry", "hindi_edit", "hindi_repair",
    "Assemble product and photo brief", "Generate and validate AI script", "Edit Hindi script",
    "validate", "fact_check", "photos.analyze", "describe_batch", "combine", "reel.render",
    "Render version", "narration", "scene", "compose", "clip.create",
}
_SCORES = {"ungrounded_claims", "length_ratio", "hindi_purity", "repairs_used",
           "hard_rules", "overlay_length", "render_success", "whatsapp_size_ok", "views_latest"}
_CHOICES = {
    "provider": {"gemini", "local", "inception", "elevenlabs"},
    "writer": {"template", "ai", "local", "inception"},
    "language": {"en", "hi"},
    "intent": {"sell", "awareness", "educate", "offer", "festival", "restock", "launch",
               "footfall", "enquiry"},
    "backend": {"edge", "gtts", "gemini", "elevenlabs", "silent"},
    "state": {"completed", "failed", "pending", "uncertain", "cancelled"},
    "freshness": {"fresh", "stale", "missing"},
    "aspect": {"9:16", "16:9", "1:1"},
    "finish_reason": {"stop", "length", "tool_calls", "function_call", "content_filter",
                      "max_tokens", "safety", "recitation", "language", "other", "blocklist",
                      "prohibited_content", "spii", "malformed_function_call", "unexpected_tool_call",
                      "finish_reason_unspecified", "unknown"},
}
_NUMBERS = {
    "duration_ms", "prompt_revision", "attempts", "latency_ms", "photos", "reused", "pending",
    "bytes", "lines", "characters", "speech_seconds", "duration_secs", "segments", "words",
    "target_words", "instruction_issues", "outputs", "scene_index", "repairs_used",
}
_MODEL = re.compile(
    r"(?:gemini-[a-z0-9.-]{1,45}|mercury(?:-[a-z0-9.-]{1,32})?|veo-[a-z0-9.-]{1,40}|"
    r"(?:qwen|llama|mistral|gemma|deepseek|phi|gpt-oss)[a-z0-9_.:-]{0,40})", re.I,
)
_EVENT_FIELDS = {
    "Photo analysis cache": {"photos", "reused", "pending", "bytes"},
    "Photo context for script": {"freshness"},
    "Script validation": {"segments", "words", "target_words", "instruction_issues"},
    "Scene configuration": {"scene"},
}
_USAGE = {"input_tokens": "input", "output_tokens": "output", "reasoning_tokens": "reasoning"}
_ID = re.compile(r"[a-f0-9]{32}")
_BASE_ATTRS = {"langfuse.observation.type", "langfuse.observation.level", "langfuse.internal.as_root",
               "langfuse.internal.is_app_root", "langfuse.observation.model.name",
               "langfuse.observation.usage_details", "langfuse.version"}
_METADATA_PREFIX = "langfuse.observation.metadata."
_CORRELATION_KEYS = {"script_trace_id", "script_session_id"}
_METADATA_KEYS = set(_CHOICES) | _NUMBERS | _CORRELATION_KEYS | {"product_hash", "content_enabled", "model"}
_CONTENT_ATTRS = {"langfuse.observation.input", "langfuse.observation.output"}
_LOCK = Lock()
_clients = {}
_observers = {}
_trace_id = ContextVar("reelfactory_langfuse_trace_id", default=None)


def _number(value):
    return type(value) in (int, float) and 0 <= value <= 10**15 and isfinite(value)


def _mask_value(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: item if key in {"product_hash", *_CORRELATION_KEYS} else _mask_value(item)
                for key, item in value.items()}
    return value


def _should_export(span):
    return span.name.startswith("reelfactory.") and span.name.removeprefix("reelfactory.") in _NAMES


def _make_client(public, secret, url):
    from langfuse import Langfuse
    from langfuse.types import MaskOtelSpansResult, OtelSpanPatch
    from opentelemetry.context import Context, attach, detach
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.id_generator import RandomIdGenerator

    class IdGenerator(RandomIdGenerator):
        def generate_trace_id(self):
            return _trace_id.get() or super().generate_trace_id()

    def mask_spans(*, params):
        patches = {}
        for identifier, span in params.spans.items():
            allowed = _BASE_ATTRS | {_METADATA_PREFIX + key for key in _METADATA_KEYS}
            if span.attributes.get(_METADATA_PREFIX + "content_enabled") == "true":
                allowed |= _CONTENT_ATTRS
            patches[identifier] = OtelSpanPatch(
                delete_attributes=tuple(key for key in span.attributes if key not in allowed),
                set_attributes={key: _mask_value(value) for key, value in span.attributes.items()
                                if key in allowed and key.removeprefix(_METADATA_PREFIX)
                                not in {"product_hash", *_CORRELATION_KEYS}},
            )
        return MaskOtelSpansResult(span_patches=patches)

    tracer = TracerProvider(resource=Resource({"service.name": "reelfactory"}),
                            shutdown_on_exit=False, id_generator=IdGenerator())
    client = Langfuse(public_key=public, secret_key=secret, base_url=url, timeout=2, environment="reelfactory",
                      tracer_provider=tracer, should_export_span=_should_export,
                      mask=lambda *, data: _mask_value(data), mask_otel_spans=mask_spans)
    # SDK 5.3 registers an unbounded shutdown. The application owns exit flushing.
    resources = client._resources
    if resources.tracer_provider is not tracer:
        return None  # Another integration initialized this SDK project first.
    atexit.unregister(resources.shutdown)

    def start(**kwargs):
        # Ambient OpenTelemetry instrumentation cannot parent an app span.
        token = attach(Context())
        try:
            return client.start_observation(**kwargs)
        finally:
            detach(token)

    return client, start


class LangfuseObserver:
    def __init__(self, client, start, root, secret, capture_content):
        self.client = client
        self.start = start
        self.root = root
        self._salt = hmac.digest(secret.encode(), str(root).encode(), "sha256")
        self.capture_content = capture_content
        self._spans = {}

    def _metadata(self, details, secrets):
        metadata = {key: redact(value, secrets) for key, choices in _CHOICES.items()
                    if isinstance(value := details.get(key), str) and value in choices}
        metadata.update({key: details[key] for key in _NUMBERS if _number(details.get(key))})
        slug = details.get("product_slug")
        if isinstance(slug, str):
            metadata["product_hash"] = hmac.digest(self._salt, slug.encode(), "sha256").hex()
        for key in _CORRELATION_KEYS:
            linked = details.get(key)
            if isinstance(linked, str) and _ID.fullmatch(linked):
                metadata[key] = linked
        return metadata

    def __call__(self, phase, name, details):
        span_id = details["span_id"]
        trace_id = details["trace_id"]
        if not trace_id or not _ID.fullmatch(trace_id):
            return
        if phase == "score" and name in _SCORES:
            value = details["value"]
            if type(value) is bool or _number(value):
                identifier = details["id"]
                observation = self._spans.get(span_id)
                timestamp = details.get("timestamp")
                if name == "views_latest" and not (
                    span_id is None and isinstance(identifier, str)
                    and re.fullmatch(r"growth:[a-f0-9]{32}:views", identifier)
                    and isinstance(timestamp, datetime) and timestamp.tzinfo is not None
                ):
                    return
                self.client.create_score(
                    name=name, value=float(value), trace_id=trace_id,
                    observation_id=observation[0].id if observation else None,
                    data_type="BOOLEAN" if type(value) is bool else "NUMERIC",
                    score_id=identifier if name == "views_latest" else None,
                    timestamp=timestamp if name == "views_latest" else None,
                )
            return
        if phase == "event":
            record = self._spans.get(span_id)
            if record and name in _EVENT_FIELDS:
                record[1].update({key: details[key] for key in _EVENT_FIELDS[name] if key in details})
                if name == "Scene configuration":
                    record[1]["scene_index"] = record[1].pop("scene", None)
            return
        if name not in _NAMES or not span_id:
            return
        if phase == "start":
            parent = self._spans.get(details["parent_span_id"])
            context = {"trace_id": trace_id, "parent_span_id": parent[0].id} if parent else None
            token = _trace_id.set(int(trace_id, 16))
            try:
                observation = self.start(name="reelfactory." + name, trace_context=context,
                                         as_type="generation" if details["kind"] == "generation" else "span")
            finally:
                _trace_id.reset(token)
            self._spans[span_id] = (observation, {})
        elif phase == "end" and (record := self._spans.pop(span_id, None)):
            observation, extra = record
            try:
                secrets = configured_secrets(self.root / ".env")
                metadata = self._metadata({**extra, **details}, secrets)
                payload = {"metadata": metadata}
                if details.get("state") == "failed":
                    payload["level"] = "ERROR"
                if details["kind"] == "generation" or name == "clip.create":
                    model = details.get("model")
                    if isinstance(model, str) and _MODEL.fullmatch(model):
                        if details["kind"] == "generation":
                            payload["model"] = redact(model, secrets)
                        else:
                            metadata["model"] = redact(model, secrets)
                if details["kind"] == "generation":
                    payload["usage_details"] = {key: details[field] for field, key in _USAGE.items()
                                                if type(details.get(field)) is int and _number(details[field])}
                if self.capture_content:
                    for field, key in (("prompt", "input"), ("script", "output")):
                        if isinstance(value := details.get(field), str):
                            metadata["content_enabled"] = True
                            payload[key] = redact(value, secrets)
                observation.update(**payload)
            finally:
                observation.end()


def observer_for(root):
    if settings.workspace_value("REELFACTORY_LANGFUSE", root) != "1":
        return None
    root = Path(root or paths.default_workspace()).resolve()
    public, secret, base = settings.langfuse_values(root / ".env")
    if not (public and secret and base):
        return None
    url = settings.langfuse_url(base)
    capture = settings.workspace_value("REELFACTORY_LANGFUSE_CONTENT", root) == "1"
    with _LOCK:
        if public not in _clients:
            try:
                connection = _make_client(public, secret, url)
            except ImportError:
                return None
            if not connection:
                return None
            _clients[public] = (secret, url, *connection)
        saved_secret, saved_url, client, start = _clients[public]
        if (secret, url) != (saved_secret, saved_url):
            return None  # The SDK caches clients by public key. Restart after editing this project.
        key = (root, public, capture)
        if key not in _observers:
            _observers[key] = LangfuseObserver(client, start, root, secret, capture)
        return _observers[key]


def flush(timeout=2.0):
    """Give all initialized clients a shared, bounded exit window."""
    if not _clients:
        return
    deadline = monotonic() + timeout
    if not _LOCK.acquire(timeout=max(0, deadline - monotonic())):
        return
    try:
        clients = [client for _, _, client, _ in _clients.values()]
    finally:
        _LOCK.release()

    def finish(client):
        try:
            client.flush()
        except Exception:
            pass

    workers = [Thread(target=finish, args=(client,), daemon=True) for client in clients]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(max(0, deadline - monotonic()))
