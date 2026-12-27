"""Focused route handlers registered by ``reelfactory.web.app.create_app``."""
from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import zlib
from dataclasses import asdict, replace
from functools import partial
from pathlib import Path

import yaml
from flask import redirect, render_template, request, send_from_directory, url_for
from werkzeug.utils import secure_filename

from ..domain import effects as rf_effects, fact_check, templates as rf_templates
from ..domain.media_rules import ASPECTS, RenderError
from ..domain.models import (
    Brand, CTA_ACTIONS, IMAGE_EXTS, INTENTS, MEDIA_EXTS, Product, TONES, VIDEO_EXTS,
    next_photo_index, order_photos, read_yaml, write_yaml,
)
from ..jobs import product_sets as collections
from ..pipeline import build as pipeline_build
from ..pipeline.build import PRESETS, TTS_CHOICES, shot_photos
from ..pipeline.options import RenderOptions, WriterOptions
from ..pipeline.render import photo_advice, validate_photos, validate_video
from ..providers.llm.gemini import GeminiError
from ..providers.llm.inception import HostedScriptError
from ..providers.llm.local import LocalLLMError
from ..providers.stock import stock
from ..providers.stock.stock import StockError
from ..providers.tts import voice as rf_voice
from ..providers.tts.voice import TTSError
from ..providers.vision import photo_analysis
from ..scripting import service as scripting_service, template_writer as copywriter
from ..scripting.service import SCRIPT_CHOICES
from ..scripting.template_writer import Segment
from ..storage import atomic_text, file_lock
from ..storage import catalog as importer
from ..workflows import script_runs
from . import helpers as h
from .diagnostics import record_failure
from .preview_cache import PreviewCache
from ..jobs import preflight


def register(app, ctx):
    @app.get("/")
    def index():
        brand, brand_error = h._try_load_brand(ctx.brand_path)
        products, product_errors = h._list_products(ctx.products_root)
        checks = preflight.run(brand)
        return render_template(
            "index.html", brand=brand, brand_error=brand_error,
            products=products, product_errors=product_errors,
            checks=checks, checks_blocking=preflight.blocking(checks),
            notice=request.args.get("notice", ""),
        )

    # ------------------------------------------------------------------ brand

    @app.get("/brand")
    def brand_edit():
        return _brand_page()

    def _brand_page(error: str = "", status: int = 200, pending: dict | None = None):
        # `pending` is the half-saved state of a submission that was rejected.
        # Showing it back instead of re-reading the file matters: this form is
        # four tabs of settings saved in one go, so re-reading disk after a
        # rejected upload would quietly discard everything else the user had
        # just typed.
        if pending is not None:
            raw = pending
        else:
            try:
                raw = read_yaml(ctx.brand_path) if ctx.brand_path.exists() else {}
            except ValueError as exc:
                return _repair_page("brand", ctx.brand_path, str(exc))
        defaults = Brand()
        for key, _label in h.BRAND_AI_FIELDS + h.BRAND_COLOR_FIELDS + h.BRAND_VOICE_FIELDS + h.BRAND_ELEVENLABS_FIELDS:
            if not raw.get(key):
                raw[key] = getattr(defaults, key)
        # brand.yaml is hand-editable, so it can hold anything: an explicit
        # `null` (the file ships several), a colour without its #, a volume
        # typed as "0.2". Coerce here rather than in the template -- a
        # template that does arithmetic on whatever YAML handed it turns a
        # typo in a config file into a 500 on the page you'd fix it from.
        return render_template(
            "brand_edit.html",
            raw={k: ("" if v is None else v) for k, v in raw.items()},
            swatches={key: h._as_hex(raw.get(key)) for key, _ in h.BRAND_COLOR_FIELDS},
            music_volume=h._as_volume(raw.get("music_volume")),
            intents=INTENTS, edge_voices=h.EDGE_VOICES,
            template_names=rf_templates.available(),
            text_fields=h.BRAND_TEXT_FIELDS, color_fields=h.BRAND_COLOR_FIELDS,
            voice_fields=h.BRAND_VOICE_FIELDS, ai_fields=h.BRAND_AI_FIELDS,
            elevenlabs_fields=h.BRAND_ELEVENLABS_FIELDS,
            default_fields=h.BRAND_DEFAULT_FIELDS, font_fields=h.BRAND_FONT_FIELDS,
            assets=[
                {"key": key, "label": label, "hint": hint,
                 "value": raw.get(key) or "", "exists": h._asset_exists(ctx.brand_path, raw.get(key)),
                 "previewable": h._served_brand_asset(ctx.brand_path, key, raw.get(key)) is not None}
                for key, label, _sub, _exts, hint in h.BRAND_ASSETS
            ],
            error=error,
        ), status

    def _repair_page(kind: str, path: Path, error: str = "", status: int = 200,
                     source: str | None = None):
        if source is None:
            try:
                source = path.read_text(encoding="utf-8")
            except OSError:
                source = ""
        return render_template(
            "config_repair.html", kind=kind, source=source, error=error,
            slug=(path.parent.name if kind == "product" else ""),
        ), status

    def _repair_yaml(kind: str, path: Path, source: str):
        try:
            data = yaml.safe_load(source) or {}
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            where = f"line {mark.line + 1}, column {mark.column + 1}" if mark else "the YAML"
            return None, f"Still not valid at {where}: {getattr(exc, 'problem', None) or exc}."
        if not isinstance(data, dict):
            return None, "The file must contain a mapping of setting names to values."
        known = set(Brand.__dataclass_fields__) if kind == "brand" else (
            set(Product.__dataclass_fields__) - {"slug", "dir", "photos"}
        )
        unknown = sorted(set(data) - known)
        if unknown:
            return None, f"Remove or correct unknown setting(s): {', '.join(unknown)}."
        if kind == "product":
            missing = [key for key in ("name_en", "name_hi") if not data.get(key)]
            if missing:
                return None, f"Required setting(s) are missing: {', '.join(missing)}."
        return data, ""

    @app.post("/brand/repair")
    def brand_repair():
        source = request.form.get("source", "")
        data, error = _repair_yaml("brand", ctx.brand_path, source)
        if error:
            return _repair_page("brand", ctx.brand_path, error, 400, source)
        # The repair editor is deliberately raw YAML; keep the user's comments
        # and layout after validation instead of normalising them away.
        atomic_text(ctx.brand_path, source)
        return redirect(url_for("brand_edit"))

    @app.post("/brand")
    def brand_save():
        current = read_yaml(ctx.brand_path) if ctx.brand_path.exists() else {}
        # Saving the visible form is also the recovery path for a hand-edited
        # file with an obsolete/typo key: retain known settings only.
        raw = {k: v for k, v in current.items() if k in Brand.__dataclass_fields__}
        for key, _ in h.BRAND_TEXT_FIELDS + h.BRAND_COLOR_FIELDS + h.BRAND_VOICE_FIELDS + h.BRAND_AI_FIELDS + h.BRAND_DEFAULT_FIELDS + h.BRAND_ELEVENLABS_FIELDS:
            raw[key] = request.form.get(key, "").strip()
        defaults = Brand()
        for key, _label in h.BRAND_AI_FIELDS + h.BRAND_COLOR_FIELDS + h.BRAND_VOICE_FIELDS + h.BRAND_ELEVENLABS_FIELDS:
            if not raw[key]:
                raw[key] = getattr(defaults, key)
        for key, _label, _hint in h.BRAND_FONT_FIELDS:
            raw[key] = request.form.get(key, "").strip()
        default_intent = request.form.get("default_intent", "sell").strip()
        raw["default_intent"] = default_intent if default_intent in INTENTS else "sell"
        chosen = request.form.get("default_template", "").strip()
        raw["default_template"] = chosen if chosen in rf_templates.available() else ""
        raw["watermark"] = request.form.get("watermark") == "on"
        # Normalise on the way out too, so one bad value can't stay in the file.
        raw["music_volume"] = h._as_volume(
            request.form.get("music_volume"), h._as_volume(raw.get("music_volume"))
        )
        raw["music_bpm"] = h._as_nonnegative_float(request.form.get("music_bpm"), 0.0)
        raw["music_offset"] = h._as_float(request.form.get("music_offset"), 0.0)
        default_tts = request.form.get("default_tts", raw.get("default_tts", "edge"))
        raw["default_tts"] = default_tts if default_tts in TTS_CHOICES else "edge"
        raw["voice_delivery"] = request.form.get("voice_delivery", raw.get("voice_delivery", "")).strip()[:1500]

        invalid_colors = [label for key, label in h.BRAND_COLOR_FIELDS if not h._HEX_COLOR.fullmatch(raw[key])]
        if invalid_colors:
            return _brand_page("Use a colour in #RRGGBB format for: " + ", ".join(invalid_colors), 400, pending=raw)
        invalid_rates = [key for key in ("rate_hi", "rate_en") if not re.fullmatch(r"[+-]\d+%", raw[key])]
        if invalid_rates:
            return _brand_page("Speaking rates must look like +0% or -10%.", 400, pending=raw)

        try:
            for key, label, subdir, exts, _hint in h.BRAND_ASSETS:
                raw[key] = h._save_brand_asset(ctx.brand_path, raw.get(key), key, label, subdir, exts)
        except ValueError as exc:
            return _brand_page(str(exc), 400, pending=raw)

        write_yaml(ctx.brand_path, raw)
        return redirect(url_for("brand_edit", tab=request.form.get("_ui_tab", "0"), saved="1"))

    @app.get("/brand/asset/<key>")
    def brand_asset(key):
        """Serve the logo or music file so the settings page can show/play it.

        Reads the path out of brand.yaml rather than taking one from the URL:
        the only two files reachable here are the two this app itself wrote.
        """
        if key not in {k for k, _l, _s, _e, _h in h.BRAND_ASSETS} or not ctx.brand_path.exists():
            return "Unknown asset.", 404
        value = read_yaml(ctx.brand_path).get(key)
        if not value:
            return "Not set.", 404
        p = h._served_brand_asset(ctx.brand_path, key, value)
        if p is None or not p.is_file():
            return "Missing file.", 404
        return send_from_directory(p.parent, p.name)

    # --------------------------------------------------------------- products


    @app.errorhandler(404)
    def not_found(error):
        # Browsers get a page with the top bar and a way back instead of
        # Flask's bare default; fetch() calls asking for JSON keep the
        # original response, which only they read.
        if request.accept_mimetypes.best == "application/json" or not request.accept_mimetypes.accept_html:
            return error
        return render_template(
            "error.html", code=404, heading="Page not found",
            message="That link doesn't lead anywhere. The product or file may have been renamed or deleted.",
        ), 404

    ctx._brand_page = _brand_page
    ctx._repair_page = _repair_page
    ctx._repair_yaml = _repair_yaml
