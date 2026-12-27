"""Persistent, bounded error logs for the local workspace."""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
import uuid
import weakref

from flask import before_render_template, current_app, g, got_request_exception, request
from ..observability import telemetry
from ..providers.llm import gemini
from ..observability.redaction import configured_secrets, redact
from ..providers.llm.inception import HostedScriptError
from ..providers.llm.local import LocalLLMError
from .debugger import Activity, bp as debugger_blueprint


class _RedactingFormatter(logging.Formatter):
    def __init__(self, env_path: Path):
        super().__init__("%(asctime)s %(levelname)s %(message)s")
        self.env_path = env_path

    def format(self, record):
        text = super().format(record)
        return redact(text, configured_secrets(self.env_path, gemini.ROOT / '.env'), preserve_route=True)

    def redact(self, text):
        return redact(text, configured_secrets(self.env_path, gemini.ROOT / '.env'))


def record_failure(error, *, force=False):
    """Log a caught exception as well as exceptions Flask handles itself."""
    if getattr(g, "failure_logged", False) and not force:
        return
    g.failure_logged = True
    if getattr(g, 'trace_token', None) is None:
        activity = current_app.extensions['activity']
        reference = g.request_id
        activity.start(reference, request.url_rule.rule if request.url_rule else '<unmatched>')
        g.trace_token = telemetry.sink.set(lambda label, details: activity.add(reference, label, details))
    # The live viewer receives only the first error line, not raw model output
    # or traceback locals. The full redacted traceback stays in the local log.
    message = re.split(r'(?i)raw (?:text|response):', str(error).split('\n', 1)[0])[0][:600]
    if isinstance(error, (gemini.GeminiError, HostedScriptError, LocalLLMError)):
        # Provider errors may quote prompts, remote response bodies or endpoint URLs.
        message = 'Model request failed'
    telemetry.event('Error', state='failed', error=type(error).__name__, message=message)
    details = (type(error), error, error.__traceback__) if isinstance(error, BaseException) else None
    current_app.extensions["error_logger"].error(
        "request_id=%s method=%s route=%s path=%r endpoint=%s failure=%s",
        g.request_id, request.method,
        request.url_rule.rule if request.url_rule else "<unmatched>", request.path, request.endpoint,
        error, exc_info=details,
    )


def configure_diagnostics(app, workspace: Path):
    log_path = workspace.resolve() / "logs" / "reelfactory.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_path, maxBytes=2 * 1024 * 1024, backupCount=5,
                                  encoding="utf-8", delay=True)
    formatter = _RedactingFormatter(workspace / ".env")
    handler.setFormatter(formatter)
    logger = logging.Logger(f"reelfactory.errors.{id(app)}", level=logging.INFO)
    logger.addHandler(handler)
    logger.propagate = False
    app.extensions["error_logger"] = logger
    app.extensions['activity'] = Activity(logger, formatter.redact)
    app.register_blueprint(debugger_blueprint)
    app.config["ERROR_LOG_PATH"] = str(log_path)
    weakref.finalize(app, handler.close)
    logger.info("Application initialized pid=%s", os.getpid())

    @app.before_request
    def identify_request():
        g.telemetry_workspace = telemetry.workspace(workspace)
        g.telemetry_workspace.__enter__()
        g.request_id = uuid.uuid4().hex[:16]
        g.failure_logged = False
        g.trace_token = None
        if request.method == 'POST' and not request.path.endswith('/fact-check'):
            activity = app.extensions['activity']
            reference = g.request_id
            route = request.url_rule.rule if request.url_rule else '<unmatched>'
            activity.start(reference, route)
            g.trace_token = telemetry.sink.set(lambda label, details: activity.add(reference, label, details))

    @app.teardown_request
    def clear_trace(error):
        try:
            token = getattr(g, 'trace_token', None)
            if token is not None:
                try:
                    if error is not None:
                        app.extensions['activity'].finish(g.request_id, 'failed', 500)
                finally:
                    telemetry.sink.reset(token)
                    g.trace_token = None
        finally:
            context = g.pop('telemetry_workspace', None)
            if context is not None:
                context.__exit__(None, None, None)

    def unhandled(sender, exception, **extra):
        record_failure(exception, force=True)

    def template_error(sender, template, context, **extra):
        if context.get("error") and not g.failure_logged:
            record_failure(sys.exc_info()[1] or context["error"])

    got_request_exception.connect(unhandled, app, weak=False)
    before_render_template.connect(template_error, app, weak=False)

    @app.after_request
    def finish_request(response):
        response.headers["X-Request-ID"] = g.request_id
        if getattr(g, 'trace_token', None) is not None:
            app.extensions['activity'].finish(g.request_id,
                'failed' if g.failure_logged or response.status_code >= 400 else 'completed', response.status_code)
        if response.status_code >= 400 and not g.failure_logged:
            logger.warning("request_id=%s method=%s route=%s status=%s",
                           g.request_id, request.method,
                           request.url_rule.rule if request.url_rule else "<unmatched>",
                           response.status_code)
        return response

    @app.errorhandler(500)
    def internal_error(error):
        # The normal page first, so the top bar and a way back stay on screen.
        # If the templates themselves are what broke, fall through to the
        # standalone HTML below, which needs nothing but this function.
        try:
            from flask import render_template
            return render_template(
                "error.html", code=500, heading="Something went wrong",
                message="The request failed. You can share the reference below to help find the cause.",
                reference=g.request_id,
            ), 500
        except Exception:
            pass
        return (
            "<!doctype html><html lang='en'><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            "<title>Something went wrong — Reel Factory</title>"
            "<main style='max-width:640px;margin:10vh auto;padding:24px;font:18px/1.6 system-ui'>"
            "<h1>Something went wrong</h1><p>The error details have been saved in "
            "<code>logs/reelfactory.log</code>.</p>"
            f"<p>Error reference: <strong>{g.request_id}</strong></p>"
            "<p>You can share this reference to help find the failure.</p>"
            "<a href='/'>Back to products</a></main></html>", 500,
        )
