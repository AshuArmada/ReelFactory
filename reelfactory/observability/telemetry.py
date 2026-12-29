"""Context-local tracing, with the legacy debug and progress event interface."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from time import monotonic
from uuid import uuid4

sink = ContextVar('reelfactory_trace', default=None)
_observers = ContextVar("reelfactory_observers", default=())
_exporter = ContextVar("reelfactory_exporter", default=None)
_span = ContextVar("reelfactory_span", default=None)
_trace = ContextVar("reelfactory_current_trace", default=None)
_workspace = ContextVar("reelfactory_workspace", default=None)
_generation_name = ContextVar("reelfactory_generation_name", default="draft")
_private_content = ContextVar("reelfactory_private_content", default=())


@contextmanager
def observe(callback):
    """Append an observer receiving (phase, name, details)."""
    token = _observers.set((*_observers.get(), callback))
    try:
        yield
    finally:
        _observers.reset(token)


@contextmanager
def workspace(root):
    token = _workspace.set(root if root is not None else _workspace.get())
    try:
        yield
    finally:
        _workspace.reset(token)


@contextmanager
def private_content(*values):
    token = _private_content.set((*_private_content.get(), *(v for v in values if v)))
    try:
        yield
    finally:
        _private_content.reset(token)


def _notify(phase, name, details, span=None, *, trace_id=None):
    if span is not None:
        trace_id = span.trace_id
    exporter = _exporter.get()
    for callback in (*_observers.get(), *((exporter,) if exporter else ())):
        try:
            callback(phase, name, {
                **details, "trace_id": trace_id,
                "span_id": span.span_id if span else None,
                "parent_span_id": span.parent_span_id if span else None,
            })
        except Exception:
            pass


def event(label, **details):
    callback = sink.get()
    if callback:
        # Observability must never turn a successful render into a failure.
        try:
            callback(label, details)
        except Exception:
            pass
    span = _span.get()
    if span and label in {"Gemini attempt", "Local model attempt", "Inception attempt"}:
        recorder = _active_generation.get()
        if recorder is not None:
            recorder.details["attempts"] = recorder.details.get("attempts", 0) + 1
    if (trace_span := _trace.get()) and label in {
        "Retry script format", "Retry script instructions", "Retry Hindi edit", "Retry script facts",
        "Retry line rewrite",
    }:
        trace_span.details["repairs_used"] = trace_span.details.get("repairs_used", 0) + 1
    _notify("event", label, details, span)


@dataclass
class Span:
    trace_id: str
    span_id: str
    parent_span_id: str | None
    details: dict = field(default_factory=dict)
    capture_content: bool = False

    def usage(self, **counts):
        self.details.update({key: value for key, value in counts.items() if value is not None})

    def finish_reason(self, value):
        self.details["finish_reason"] = value

    def content(self, *, prompt=None, script=None):
        if self.capture_content:
            from .redaction import redact
            self.details.update({key: redact(value, _private_content.get(), media_filenames=True) for key, value in
                                 (("prompt", prompt), ("script", script)) if isinstance(value, str)})


_active_generation = ContextVar("reelfactory_generation", default=None)


def current_trace_id():
    span = _span.get()
    return span.trace_id if span else None


@contextmanager
def _scope(name, kind, labels, *, root=False, capture_content=False):
    parent = None if root else _span.get()
    span = Span(parent.trace_id if parent else uuid4().hex, uuid4().hex[:16],
                parent.span_id if parent else None, dict(labels), capture_content)
    token = _span.set(span)
    started = monotonic()
    state = "completed"
    _notify("start", name, {**span.details, "kind": kind}, span)
    try:
        yield span
    except BaseException:
        state = "failed"
        raise
    finally:
        _span.reset(token)
        _notify("end", name, {"state": state, **span.details, "kind": kind,
                              "duration_ms": int((monotonic() - started) * 1000)}, span)


@contextmanager
def _export():
    from .langfuse_sink import observer_for
    try:
        observer = observer_for(_workspace.get())
    except Exception:
        observer = None
    token = _exporter.set(observer)
    try:
        yield bool(observer and observer.capture_content)
    finally:
        _exporter.reset(token)


@contextmanager
def trace(name, **labels):
    """Start a user action with a fresh trace ID, even inside another trace."""
    with _export() as capture, _scope(name, "trace", labels, root=True, capture_content=capture) as span:
        token = _trace.set(span)
        try:
            yield span
        finally:
            _trace.reset(token)


@contextmanager
def span(name, **labels):
    """A hierarchy-only span for operations that do not update legacy progress."""
    with _scope(name, "span", labels) as recorder:
        yield recorder


@contextmanager
def generation(name, *, provider, model, prompt_revision=None):
    with _export() as capture, _scope(
        name, "generation", {"provider": provider, "model": model, "prompt_revision": prompt_revision},
        capture_content=capture,
    ) as span:
        token = _active_generation.set(span)
        try:
            yield span
        finally:
            _active_generation.reset(token)


def active_generation():
    return _active_generation.get()


@contextmanager
def generation_name(name):
    token = _generation_name.set(name)
    try:
        yield
    finally:
        _generation_name.reset(token)


def model_generation_name():
    return _generation_name.get()


def score(name, value, *, comment="", id=None, trace_id=None, timestamp=None):
    details = {"value": value, "comment": comment, "id": id, "timestamp": timestamp}
    if trace_id is not None:
        with _export():
            _notify("score", name, details, trace_id=trace_id)
    else:
        _notify("score", name, details, _span.get())


@contextmanager
def stage(label, *, span_name=None, **labels):
    started = monotonic()
    with _scope(span_name or label, "span", labels) as span:
        event(label, state='started')
        try:
            yield span
        except Exception as exc:
            event(label, state='failed', seconds=round(monotonic() - started, 2), error=type(exc).__name__)
            raise
        else:
            event(label, state='completed', seconds=round(monotonic() - started, 2))


def traced(label, *, span_name=None):
    def decorate(function):
        @wraps(function)
        def call(*args, **kwargs):
            with stage(label, span_name=span_name):
                return function(*args, **kwargs)
        return call
    return decorate
