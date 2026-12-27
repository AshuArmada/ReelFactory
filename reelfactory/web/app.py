"""Local web UI for entering brand/product data, uploading photos, and
triggering builds -- an alternative to hand-editing yaml files.

Single-user, local-only tool: no auth, builds can run synchronously or through
the durable background render queue while the local server is running.
API settings can be edited in the browser; keys stay in local .env files.
"""
from __future__ import annotations

import re
import shutil
import types
import json
import secrets
import tempfile
import stat
import sys
import os
import subprocess
import hashlib
import time
import zlib
from functools import partial, wraps
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path

import yaml
from flask import Flask, redirect, render_template, request, send_from_directory, url_for
from werkzeug.utils import secure_filename

from ..pipeline import build as pipeline_build
from ..pipeline.build import PRESETS, TTS_CHOICES, shot_photos
from ..pipeline.options import RenderOptions, WriterOptions
from ..scripting import service as scripting_service
from ..scripting.service import SCRIPT_CHOICES
from .. import preflight, script_runs
from .. import photo_analysis
from .. import script as copywriter
from .. import stock
from .. import collections
from .. import templates as rf_templates
from .. import effects as rf_effects
from ..ad_prompt import ALL_ROLES
from ..config import (
    Brand, CTA_ACTIONS, IMAGE_EXTS, INTENTS, MEDIA_EXTS, Product, TONES, VIDEO_EXTS,
    next_photo_index, order_photos, read_yaml, write_yaml,
)
from ..script import Segment
from ..gemini import GeminiError
from ..local_llm import LocalLLMError
from ..hosted_script import HostedScriptError
from ..render import ASPECTS, RenderError, photo_advice, validate_video, validate_photos
from ..storage import file_lock, atomic_text
from ..stock import StockError
from ..voice import TTSError
from .. import voice as rf_voice
from .. import fact_check
from .. import importer
from .diagnostics import configure_diagnostics, record_failure
from .preview_cache import PreviewCache

LANGS = list(copywriter.LANGS)
# Roles an edited line may carry. The role picks the on-screen style, so it is
# a closed list -- "custom" is the neutral body style, used for hand-added lines.
SEGMENT_ROLES = list(ALL_ROLES) + ["custom"]
VARIANT_COUNT = 3
# Edge speaking-pace choices on the Review step; "" means the brand's own rate.
VOICE_RATES = ("", "-10%", "+0%", "+6%")
# Voice audition: one line, never a whole script, and a bounded disk cache.
TTS_SAMPLE_MAX_CHARS = 600
TTS_SAMPLE_CACHE_FILES = 200
# One screenful of stock results. Enough to choose from without a wall of
# thumbnails, and small enough that both free API tiers stay comfortable.
STOCK_COUNT = 24

BRAND_TEXT_FIELDS = [
    ("name", "Brand name"),
    ("tagline_en", "Tagline (English)"),
    ("tagline_hi", "Tagline (Hindi)"),
    ("city", "City"),
    ("phone", "Phone"),
    ("whatsapp", "WhatsApp"),
    ("website", "Website"),
    ("address", "Shop / showroom address"),
    ("hours", "Opening hours"),
    ("instagram", "Instagram handle"),
    ("established", "In business since (year)"),
]
BRAND_DEFAULT_FIELDS = [
    ("category", "Business category (e.g. furniture, restaurant, coaching)"),
    ("audience", "Default audience"),
]
BRAND_COLOR_FIELDS = [
    ("primary_color", "Primary colour"),
    ("secondary_color", "Secondary colour"),
    ("text_color", "Text colour"),
]
# edge-tts's full Hindi/Indian-English roster (`edge-tts --list-voices`), so
# picking a voice is choosing from a list of names that are known to work
# rather than typing one from memory and finding out it's wrong at build time.
# Expressive is a distinct model tuned for livelier, ad-read delivery rather
# than the flatter default -- worth surfacing since nothing else names it.
EDGE_VOICES = {
    "hi": [
        ("hi-IN-MadhurNeural", "Madhur — male"),
        ("hi-IN-SwaraNeural", "Swara — female"),
    ],
    "en": [
        ("en-IN-NeerjaNeural", "Neerja — female"),
        ("en-IN-NeerjaExpressiveNeural", "Neerja Expressive — female, livelier ad-read delivery"),
        ("en-IN-PrabhatNeural", "Prabhat — male"),
    ],
}

BRAND_VOICE_FIELDS = [
    ("voice_hi", "Hindi voice (edge-tts)"),
    ("voice_en", "English voice (edge-tts)"),
    ("rate_hi", "Hindi speaking rate"),
    ("rate_en", "English speaking rate"),
]
BRAND_ELEVENLABS_FIELDS = [
    ("elevenlabs_voice_hi", "ElevenLabs Hindi voice ID"),
    ("elevenlabs_voice_en", "ElevenLabs English voice ID"),
    ("elevenlabs_model", "ElevenLabs model ID"),
]
BRAND_FONT_FIELDS = [
    ("font_hi", "Hindi font", "Leave blank to auto-pick. Set only if Hindi renders as boxes."),
    ("font_en", "English font", "Leave blank to auto-pick."),
]
# Uploaded rather than typed: these are the two brand settings that are files,
# and hand-editing brand.yaml to point at one is exactly the chore the web UI
# exists to remove. Saved next to brand.yaml and stored as a relative path, so
# the whole folder stays portable.
BRAND_ASSETS = [
    ("logo", "Logo", "logo", IMAGE_EXTS,
     "A transparent PNG works best. It replaces the brand-name watermark."),
    ("music", "Background music", "music", {".mp3", ".m4a", ".wav", ".aac", ".ogg"},
     "Royalty-free tracks only. It is auto-ducked under the voice."),
]
BRAND_AI_FIELDS = [
    ("gemini_script_model", "Gemini script model"),
    ("gemini_tts_model", "Gemini TTS model"),
    ("gemini_voice", "Gemini voice"),
    ("local_script_model", "Local model name (e.g. llama3.1)"),
    ("local_base_url", "Local model server URL"),
]

PRODUCT_LANG_FIELDS = [
    ("material", "material"), ("sizes", "sizes"),
    ("warranty", "warranty"), ("delivery", "delivery"),
]

PRODUCT_FORM_FIELDS = {
    "name_en", "name_hi", "price", "old_price", "tone", "intent", "template",
    "seed", "cta_action", "cta_detail", "cta_detail_hi", "target_seconds",
    "category", "audience", "audience_hi", "occasion", "occasion_hi", "offer",
    "offer_hi", "offer_ends", "offer_ends_hi", "urgency", "urgency_hi",
    "usp_en", "usp_hi", "hashtags", "proof_points", "proof_points_hi",
    "must_say", "must_say_hi", "avoid", "specs", "specs_hi", "script_en",
    "script_hi", "overlay_en", "overlay_hi",
} | {key for key, _ in PRODUCT_LANG_FIELDS} | {
    f"{key}_hi" for key, _ in PRODUCT_LANG_FIELDS
}


def _not_found_page(message: str):
    """A missing product or folder, as a real page with the top bar and a way
    back -- these were bare text responses before."""
    return render_template("error.html", code=404, heading="Not found", message=message), 404


def create_app(brand_path: Path, products_root: Path, out_root: Path) -> Flask:
    bundle_web = Path(__file__).resolve().parent
    app = Flask(
        __name__,
        template_folder=str(bundle_web / "templates"),
        static_folder=str(bundle_web / "static"),
    )
    explicit_secret = os.environ.get("REELFACTORY_SECRET_KEY")
    if explicit_secret:
        app.secret_key = explicit_secret
    elif app.config.get("TESTING"):
        app.secret_key = secrets.token_hex(32)
    else:
        state_key = brand_path.parent / ".reelfactory-secret-key"
        try:
            state_key.parent.mkdir(parents=True, exist_ok=True)
            if not state_key.exists():
                state_key.write_text(secrets.token_hex(32), encoding="ascii")
            app.secret_key = state_key.read_text(encoding="ascii").strip()
            if len(app.secret_key) < 32:
                raise ValueError("invalid key")
        except (OSError, ValueError):
            app.secret_key = secrets.token_hex(32)
    app.config["PRODUCTS_ROOT"] = products_root
    reviews = script_runs.ScriptRuns(brand_path.parent)
    reviews.cleanup_expired()
    configure_diagnostics(app, brand_path.parent)
    from .security import configure as configure_security
    configure_security(app)
    from .api_settings import register as register_api_settings
    register_api_settings(app, brand_path)
    from .growth import register as register_growth, brief_for_product, research_instructions
    register_growth(app, brand_path, products_root, out_root)
    from .render_jobs import register as register_render_jobs
    register_render_jobs(app, brand_path.parent, out_root)
    from .ai_video import register as register_ai_video
    register_ai_video(app, brand_path.parent, products_root)
    from .frame_editor import register as register_frame_editor
    register_frame_editor(app, products_root)

    def product_transaction(view):
        @wraps(view)
        def locked(slug):
            if not (products_root / slug).is_dir():
                return {"error": "No such product."}, 404
            with file_lock(products_root / slug / "product.yaml"):
                return view(slug)
        return locked

    @app.before_request
    def reject_noncanonical_slugs():
        """Never let an encoded dot/backslash segment escape a configured root."""
        slug = (request.view_args or {}).get("slug")
        if slug is not None and (
            _safe_child_dir(products_root, slug) is None
            or _safe_child_dir(out_root, slug) is None
        ):
            return _not_found_page("No such product or output folder.")

    app.jinja_env.filters["as_lines"] = lambda v: "\n".join(v) if isinstance(v, list) else (v or "")
    app.jinja_env.filters["is_clip"] = lambda n: Path(str(n)).suffix.lower() in VIDEO_EXTS
    app.jinja_env.filters["as_kv"] = (
        lambda v: "\n".join(f"{k}: {val}" for k, val in v.items()) if isinstance(v, dict) else (v or "")
    )
    products_root.mkdir(parents=True, exist_ok=True)
    out_root.mkdir(parents=True, exist_ok=True)

    def _preview_ctx(previews, form=None) -> dict:
        return dict(previews=previews, steer=(form.get("steer", "").strip() if form else ""),
                    save_name=(form.get("save_name", "") if form else ""))

    def _build_page_ctx(slug: str, form=None) -> dict:
        brand_defaults, _error = _try_load_brand(brand_path)
        brand_defaults = brand_defaults or Brand()
        # After a build the page re-renders, so echo back what was actually
        # submitted -- otherwise every option silently resets to the default
        # and the second build of the day is built with the wrong settings.
        chosen = dict(
            lang=(form.getlist("lang") or ["hi"]) if form else list(LANGS),
            aspect=(form.getlist("aspect") or ["9:16"]) if form else ["9:16"],
            script=_selected_script_writer(form) if form else "template",
            tts=(form.get("tts") if form else None) or brand_defaults.default_tts,
            voice_rate=(form.get("voice_rate", "") if form else ""),
            voice_delivery=(form.get("voice_delivery", brand_defaults.voice_delivery) if form else brand_defaults.voice_delivery),
            preset=(form.get("preset") if form else None) or "medium",
            template=(form.get("template") if form else None) or "",
            visual_effects=(form.get("visual_effects", "none") if form else "none"),
            effect_strength=(form.get("effect_strength", "0.7") if form else "0.7"),
            no_music=(form.get("no_music") == "on") if form else False,
            whatsapp_safe=(form.get("whatsapp_safe") == "on") if form else False,
        )

        if chosen["script"] not in SCRIPT_CHOICES:
            chosen["script"] = "template"

        photo_names = _ordered_photo_names(products_root, slug)
        collection_names = []
        collection_media = {}
        try:
            collection = Product.load(products_root / slug)
            collection_names = [m["facts"]["name_en"] for m in collection.collection_members]
            collection_media = {m["slug"]: {"name": m["facts"]["name_en"], "media": list(m["media"].values())}
                                for m in collection.collection_members}
        except (ValueError, FileNotFoundError):
            pass  # The caller presents configuration errors in the normal panel.
        return dict(
            slug=slug, langs=LANGS, aspects=list(ASPECTS),
            recent_review=reviews.latest(slug) if form is None and script_runs.enabled() else None,
            script_choices=SCRIPT_CHOICES, tts_choices=TTS_CHOICES,
            presets=PRESETS, outputs=_list_outputs(out_root / slug),
            output_types={name: ("recipe" if name.endswith(".recipe.json") else
                                 "caption" if name.endswith(".txt") else "file")
                          for name in _list_outputs(out_root / slug)},
            chosen=chosen, roles=SEGMENT_ROLES, variant_count=VARIANT_COUNT,
            saved_scripts=_load_saved_scripts(products_root, slug),
            # The script editor shows the photo each line will be rendered
            # over, so it needs the same ordered list the build will use.
            product_photos=photo_names,
            media_accept=",".join(sorted(MEDIA_EXTS)),
            video_accept=",".join(sorted(VIDEO_EXTS)),
            image_accept=",".join(sorted(IMAGE_EXTS)),
            photo_notes=_photo_notes(products_root / slug / "photos", photo_names),
            template_names=rf_templates.available(),
            effect_presets=rf_effects.PRESETS,
            collection_names=collection_names,
            collection_media=collection_media,
            research_brief=brief_for_product((form.get("research_brief_id", "") if form is not None
                                             else request.args.get("brief", "")), slug),
            use_research=(form.get("use_research") == "on") if form is not None else True,
        )

    def _product_form_ctx(**extra) -> dict:
        return dict(
            tones=TONES, lang_fields=PRODUCT_LANG_FIELDS, intents=INTENTS,
            cta_actions=CTA_ACTIONS, template_names=rf_templates.available(),
            media_accept=",".join(sorted(MEDIA_EXTS)), **extra,
        )

    def _photo_analysis_ctx(prod_dir: Path, names) -> dict:
        info = photo_analysis.status(prod_dir, names)
        return {"photo_analysis": info}

    # ------------------------------------------------------------- dashboard

    @app.get("/")
    def index():
        brand, brand_error = _try_load_brand(brand_path)
        products, product_errors = _list_products(products_root)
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
                raw = read_yaml(brand_path) if brand_path.exists() else {}
            except ValueError as exc:
                return _repair_page("brand", brand_path, str(exc))
        defaults = Brand()
        for key, _label in BRAND_AI_FIELDS + BRAND_COLOR_FIELDS + BRAND_VOICE_FIELDS + BRAND_ELEVENLABS_FIELDS:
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
            swatches={key: _as_hex(raw.get(key)) for key, _ in BRAND_COLOR_FIELDS},
            music_volume=_as_volume(raw.get("music_volume")),
            intents=INTENTS, edge_voices=EDGE_VOICES,
            template_names=rf_templates.available(),
            text_fields=BRAND_TEXT_FIELDS, color_fields=BRAND_COLOR_FIELDS,
            voice_fields=BRAND_VOICE_FIELDS, ai_fields=BRAND_AI_FIELDS,
            elevenlabs_fields=BRAND_ELEVENLABS_FIELDS,
            default_fields=BRAND_DEFAULT_FIELDS, font_fields=BRAND_FONT_FIELDS,
            assets=[
                {"key": key, "label": label, "hint": hint,
                 "value": raw.get(key) or "", "exists": _asset_exists(brand_path, raw.get(key)),
                 "previewable": _served_brand_asset(brand_path, key, raw.get(key)) is not None}
                for key, label, _sub, _exts, hint in BRAND_ASSETS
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
        data, error = _repair_yaml("brand", brand_path, source)
        if error:
            return _repair_page("brand", brand_path, error, 400, source)
        # The repair editor is deliberately raw YAML; keep the user's comments
        # and layout after validation instead of normalising them away.
        atomic_text(brand_path, source)
        return redirect(url_for("brand_edit"))

    @app.post("/brand")
    def brand_save():
        current = read_yaml(brand_path) if brand_path.exists() else {}
        # Saving the visible form is also the recovery path for a hand-edited
        # file with an obsolete/typo key: retain known settings only.
        raw = {k: v for k, v in current.items() if k in Brand.__dataclass_fields__}
        for key, _ in BRAND_TEXT_FIELDS + BRAND_COLOR_FIELDS + BRAND_VOICE_FIELDS + BRAND_AI_FIELDS + BRAND_DEFAULT_FIELDS + BRAND_ELEVENLABS_FIELDS:
            raw[key] = request.form.get(key, "").strip()
        defaults = Brand()
        for key, _label in BRAND_AI_FIELDS + BRAND_COLOR_FIELDS + BRAND_VOICE_FIELDS + BRAND_ELEVENLABS_FIELDS:
            if not raw[key]:
                raw[key] = getattr(defaults, key)
        for key, _label, _hint in BRAND_FONT_FIELDS:
            raw[key] = request.form.get(key, "").strip()
        default_intent = request.form.get("default_intent", "sell").strip()
        raw["default_intent"] = default_intent if default_intent in INTENTS else "sell"
        chosen = request.form.get("default_template", "").strip()
        raw["default_template"] = chosen if chosen in rf_templates.available() else ""
        raw["watermark"] = request.form.get("watermark") == "on"
        # Normalise on the way out too, so one bad value can't stay in the file.
        raw["music_volume"] = _as_volume(
            request.form.get("music_volume"), _as_volume(raw.get("music_volume"))
        )
        raw["music_bpm"] = _as_nonnegative_float(request.form.get("music_bpm"), 0.0)
        raw["music_offset"] = _as_float(request.form.get("music_offset"), 0.0)
        default_tts = request.form.get("default_tts", raw.get("default_tts", "edge"))
        raw["default_tts"] = default_tts if default_tts in TTS_CHOICES else "edge"
        raw["voice_delivery"] = request.form.get("voice_delivery", raw.get("voice_delivery", "")).strip()[:1500]

        invalid_colors = [label for key, label in BRAND_COLOR_FIELDS if not _HEX_COLOR.fullmatch(raw[key])]
        if invalid_colors:
            return _brand_page("Use a colour in #RRGGBB format for: " + ", ".join(invalid_colors), 400, pending=raw)
        invalid_rates = [key for key in ("rate_hi", "rate_en") if not re.fullmatch(r"[+-]\d+%", raw[key])]
        if invalid_rates:
            return _brand_page("Speaking rates must look like +0% or -10%.", 400, pending=raw)

        try:
            for key, label, subdir, exts, _hint in BRAND_ASSETS:
                raw[key] = _save_brand_asset(brand_path, raw.get(key), key, label, subdir, exts)
        except ValueError as exc:
            return _brand_page(str(exc), 400, pending=raw)

        write_yaml(brand_path, raw)
        return redirect(url_for("brand_edit", tab=request.form.get("_ui_tab", "0"), saved="1"))

    @app.get("/brand/asset/<key>")
    def brand_asset(key):
        """Serve the logo or music file so the settings page can show/play it.

        Reads the path out of brand.yaml rather than taking one from the URL:
        the only two files reachable here are the two this app itself wrote.
        """
        if key not in {k for k, _l, _s, _e, _h in BRAND_ASSETS} or not brand_path.exists():
            return "Unknown asset.", 404
        value = read_yaml(brand_path).get(key)
        if not value:
            return "Not set.", 404
        p = _served_brand_asset(brand_path, key, value)
        if p is None or not p.is_file():
            return "Missing file.", 404
        return send_from_directory(p.parent, p.name)

    # --------------------------------------------------------------- products

    @app.get("/products/new")
    def product_new():
        return render_template("product_edit.html", **_product_form_ctx(
            is_new=True, slug="", data={}, photos=[]))

    @app.post("/products/new")
    def product_create():
        slug = _clean_slug(request.form.get("slug", ""))
        if not slug:
            return render_template("product_edit.html", **_product_form_ctx(
                is_new=True, slug=request.form.get("slug", ""), data=request.form, photos=[],
                error="Use a folder name with lowercase letters, numbers and dashes. Windows device names such as con, aux and nul are reserved.")), 400
        prod_dir = products_root / slug
        if prod_dir.exists():
            return render_template("product_edit.html", **_product_form_ctx(
                is_new=True, slug=slug, data=request.form, photos=[],
                error=f"A product folder named '{slug}' already exists.")), 400
        uploads = request.files.getlist("photos")
        upload_error = _product_name_error(request.form) or _validate_uploads(uploads)
        if upload_error:
            return render_template("product_edit.html", **_product_form_ctx(
                is_new=True, slug=slug, data=request.form, photos=[],
                error=upload_error)), 400
        (prod_dir / "photos").mkdir(parents=True)
        data = _form_to_product_dict(request.form)
        write_yaml(prod_dir / "product.yaml", data)
        _save_uploaded_photos(prod_dir / "photos", uploads)
        return redirect(url_for("product_edit", slug=slug))

    # ------------------------------------------------------- catalog import

    import_staging = brand_path.parent / ".import-staging"

    def _import_page(text: str = "", rows=None, token: str = "", error: str = "", status: int = 200):
        valid = [r for r in rows or [] if r.ok]
        return render_template(
            "product_import.html", text=text, rows=rows, token=token, error=error,
            valid=valid, invalid=[r for r in rows or [] if not r.ok],
            columns=importer.TEXT_FIELDS + importer.LIST_FIELDS,
        ), status

    @app.get("/products/import")
    def product_import():
        return _import_page()[0]

    @app.post("/products/import")
    def product_import_preview():
        upload = request.files.get("catalog")
        text = request.form.get("catalog_text", "")
        if upload and upload.filename:
            if Path(upload.filename).suffix.lower() not in {".csv", ".tsv", ".txt"}:
                return _import_page(text, error="Choose a .csv or .tsv file.", status=400)
            raw = upload.read(importer.MAX_BYTES + 1)
            if len(raw) > importer.MAX_BYTES:
                return _import_page(error="Catalogs are limited to 1 MB. Split the file and import it in parts.", status=400)
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                return _import_page(error="This file is not UTF-8 text. Save it as “CSV UTF-8” and try again.", status=400)
        try:
            rows = importer.parse_catalog(text, importer.existing_slugs(products_root))
        except ValueError as exc:
            return _import_page(text, error=str(exc), status=400)
        # The confirm step re-reads these exact bytes, named by their hash, so
        # what gets created is what was previewed -- not a re-posted copy that
        # a form field limit or a browser could have altered on the way.
        token = _stage_catalog(import_staging, text) if all(r.ok for r in rows) else ""
        return _import_page(text, rows, token)[0]

    @app.post("/products/import/create")
    def product_import_create():
        token = request.form.get("token", "")
        expected = request.form.getlist("expect_slug")
        text = _staged_catalog(import_staging, token)
        if text is None:
            return _import_page(error="This preview has expired. Load the catalog again.", status=400)
        try:
            rows = importer.parse_catalog(text, importer.existing_slugs(products_root))
        except ValueError as exc:
            return _import_page(text, error=str(exc), status=400)
        if not all(r.ok for r in rows) or [r.slug for r in rows] != expected:
            return _import_page(text, rows, "", error="Something changed since the preview (a product with one of "
                                "these names may have been created). Review the rows below and load the catalog again.",
                                status=409)
        try:
            created = importer.write_products(rows, products_root)
        except (ValueError, OSError) as exc:
            return _import_page(text, rows, "", error=str(exc), status=409)
        (import_staging / f"{token}.csv").unlink(missing_ok=True)
        return redirect(url_for("index", notice=f"Created {len(created)} product{'s' if len(created) != 1 else ''}. "
                                "Add photos to each one before building a reel."))

    @app.get("/products/<slug>/edit")
    def product_edit(slug):
        prod_dir = products_root / slug
        spec = prod_dir / "product.yaml"
        if not spec.exists():
            return _not_found_page(f"No product named '{slug}'.")
        try:
            data = read_yaml(spec)
        except ValueError as exc:
            return _repair_page("product", spec, str(exc))
        photos = _ordered_photo_names(products_root, slug)
        return render_template("product_edit.html", **_product_form_ctx(
            is_new=False, slug=slug, data=data, photos=photos,
            notice=request.args.get("notice", ""),
            start_step={"photos": 1, "details": 2}.get(request.args.get("step"), 0),
            manage_open=request.args.get("manage") == "1",
            photo_notes=_photo_notes(prod_dir / "photos", photos),
            photo_credits=stock.load_credits(prod_dir),
            **_photo_analysis_ctx(prod_dir, photos),
        ))

    @app.post("/products/<slug>/repair")
    @product_transaction
    def product_repair(slug):
        prod_dir = _safe_product_dir(products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return _not_found_page(f"No product named '{slug}'.")
        spec = prod_dir / "product.yaml"
        source = request.form.get("source", "")
        data, error = _repair_yaml("product", spec, source)
        if error:
            return _repair_page("product", spec, error, 400, source)
        atomic_text(spec, source)
        return redirect(url_for("product_edit", slug=slug))

    @app.post("/products/<slug>/edit")
    @product_transaction
    def product_update(slug):
        prod_dir = products_root / slug
        spec = prod_dir / "product.yaml"
        if not spec.exists():
            return _not_found_page(f"No product named '{slug}'.")
        raw = {
            k: v for k, v in read_yaml(spec).items()
            if k in Product.__dataclass_fields__ and k not in {"slug", "dir", "photos"}
        }
        uploads = request.files.getlist("photos")
        name_error = _product_name_error(request.form)
        upload_error = name_error or _validate_uploads(uploads)
        if upload_error:
            photos = _ordered_photo_names(products_root, slug)
            return render_template("product_edit.html", **_product_form_ctx(
                is_new=False, slug=slug, data=request.form, photos=photos,
                start_step=0 if name_error else 1,
                photo_notes=_photo_notes(prod_dir / "photos", photos),
                photo_credits=stock.load_credits(prod_dir),
                **_photo_analysis_ctx(prod_dir, photos), error=upload_error)), 400
        # Empty controls mean "remove this override". Drop every setting the
        # form owns before merging its non-empty representation.
        for key in PRODUCT_FORM_FIELDS:
            raw.pop(key, None)
        raw.update(_form_to_product_dict(request.form))

        photo_dir = prod_dir / "photos"
        removed = []
        failed = []
        available = set(_list_photos(photo_dir))
        for name in dict.fromkeys(request.form.getlist("delete_photo")):
            # These names came from existing files, not uploads. Sanitizing a
            # name here changes spaces/Unicode and may target a different file.
            if name not in available:
                continue
            target = photo_dir / name
            if target.resolve().parent != photo_dir.resolve():
                failed.append(name)
                continue
            try:
                _delete_photo_file(target)
                removed.append(name)
            except OSError as exc:
                record_failure(exc)
                failed.append(name)
        _save_uploaded_photos(photo_dir, uploads)
        # A deleted photo's provenance record has nothing left to describe, and
        # the numbering reuses filenames -- a stale entry would eventually be
        # read as the credit for a different photo altogether.
        if removed:
            stock.forget_credits(prod_dir, removed)

        # Written after the deletes and the uploads, so the order reflects
        # what is actually on disk now. order_photos() tolerates both drift
        # directions anyway, but storing a list full of ghosts would make
        # product.yaml steadily less readable.
        order = _form_photo_order(request.form, set(_list_photos(photo_dir)))
        if order:
            raw["photo_order"] = order
        else:
            raw.pop("photo_order", None)
        write_yaml(spec, raw)
        current_step = {"1": "photos", "2": "details"}.get(request.form.get("_ui_step"), "basics")
        notice = "Product saved."
        if removed:
            notice += f" Deleted {len(removed)} photo(s)."
        if failed:
            notice += " Could not delete: " + ", ".join(failed) + ". Close any app using these files and try again."
            current_step = "photos"
        return redirect(url_for("product_edit", slug=slug, step=current_step, notice=notice))

    @app.post("/products/<slug>/duplicate")
    def product_duplicate(slug):
        source = _safe_product_dir(products_root, slug)
        if source is None or not (source / "product.yaml").exists():
            return _not_found_page(f"No product named '{slug}'.")
        requested_slug = request.form.get("new_slug", "").strip()
        target_slug = _clean_slug(requested_slug) if requested_slug else _next_copy_slug(products_root, slug)
        target = _safe_product_dir(products_root, target_slug)
        if target is None:
            return redirect(url_for("product_edit", slug=slug, manage="1",
                                    notice="That copy needs a valid folder name."))
        if target.exists():
            return redirect(url_for("product_edit", slug=slug, manage="1",
                                    notice=f"A product called '{target_slug}' already exists."))
        # Photos and product.yaml only. Saved scripts are copied too -- they
        # are wording for this product's facts, and a duplicate starts life
        # with the same facts -- but nothing from out/ comes along: those are
        # finished videos of the *other* product.
        shutil.copytree(source, target)
        return redirect(url_for("product_edit", slug=slug, manage="1", copied=target_slug,
                                notice=f"Created a copy named '{target_slug}'."))

    @app.post("/products/<slug>/delete")
    def product_delete(slug):
        target = _safe_product_dir(products_root, slug)
        if target is None or not target.is_dir():
            return _not_found_page(f"No product named '{slug}'.")
        # Typed-name confirmation, not just a checkbox: this throws away the
        # photos and every fact entered about the product, and there is no
        # undo anywhere in the tool.
        if request.form.get("confirm_slug", "").strip() != slug:
            return redirect(url_for(
                "product_edit", slug=slug,
                manage="1", _anchor="manage-product",
                notice=f"Nothing was deleted — type '{slug}' exactly to confirm.",
            ))
        try:
            reviews.delete_product(slug)
            _remove_product_tree(target)
        except OSError as exc:
            record_failure(exc)
            note = (f"Could not fully delete '{slug}'. Close any app using its photos or videos, "
                    "check folder permissions, then try again. Finished videos were not deleted.")
            if (target / "product.yaml").exists():
                return redirect(url_for("product_edit", slug=slug, manage="1", notice=note,
                                        _anchor="manage-product"))
            return redirect(url_for("index", notice=note))
        note = f"Deleted the product '{slug}'."
        if request.form.get("delete_outputs") == "on":
            out_dir = _safe_child_dir(out_root, slug)
            if out_dir is None:
                note += " Its finished videos were kept because their folder is outside the output directory."
            elif out_dir.is_dir():
                try:
                    _remove_product_tree(out_dir)
                    note += " Its finished videos are gone too."
                except OSError as exc:
                    record_failure(exc)
                    note += " Some finished videos could not be deleted. Close any video player and remove them from the output folder."
        return redirect(url_for("index", notice=note))

    @app.get("/products/<slug>/photos/<path:filename>")
    def product_photo(slug, filename):
        prod_dir = _safe_product_dir(products_root, slug)
        if prod_dir is None:
            return _not_found_page("No such product.")
        return send_from_directory(prod_dir / "photos", filename)

    @app.post("/products/<slug>/scenes/media")
    @product_transaction
    def scene_media_upload(slug):
        """Add media without submitting or losing the scene editor's draft."""
        prod_dir = _safe_product_dir(products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return {"error": "No such product."}, 404
        upload = request.files.get("media")
        if not upload or not upload.filename:
            return {"error": "Choose a picture or clip to upload."}, 400
        rejected = _unsupported_uploads([upload])
        if rejected:
            return {"error": _upload_error(rejected)}, 400
        try:
            product_data = read_yaml(prod_dir / "product.yaml")
        except (ValueError, OSError) as exc:
            return {"error": str(exc)}, 400
        members = product_data.get("collection_members", [])
        owner = None
        if members:
            source = request.form.get("source_photo", "")
            member_slug = request.form.get("member_slug", "")
            owner = next((member for member in members if member["slug"] == member_slug), None) if member_slug else next(
                (member for member in members if source in member["media"].values()), None)
            if owner is None:
                return {"error": "Choose the product shown in this scene before uploading media."}, 400
        # Unique names keep simultaneous uploads and existing scene choices safe.
        name = "scene-" + secrets.token_hex(12) + Path(upload.filename.replace("\\", "/")).suffix.lower()
        photo_dir = prod_dir / "photos"
        destination = photo_dir / name
        try:
            photo_dir.mkdir(parents=True, exist_ok=True)
            upload.save(destination)
            if not destination.stat().st_size:
                destination.unlink()
                return {"error": "That file is empty. Choose another picture or clip."}, 400
            if destination.suffix.lower() in VIDEO_EXTS:
                validate_video(destination)
            else:
                validate_photos([destination])
            if owner is not None:
                # Collection snapshots track which product each picture shows.
                # Keep replacements with the source picture's product only.
                owner["media"][name] = name
                write_yaml(prod_dir / "product.yaml", product_data)
        except (OSError, RenderError) as exc:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass
            record_failure(exc)
            if isinstance(exc, RenderError):
                return {"error": str(exc)}, 400
            return {"error": "Could not save the upload. Check available disk space and try again."}, 500
        return {"name": name, "member_slug": owner["slug"] if owner else "",
                "url": url_for("product_photo", slug=slug, filename=name)}, 201

    @app.post("/products/<slug>/photos/analyze")
    def product_photos_analyze(slug):
        prod_dir = _safe_product_dir(products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return _not_found_page(f"No product named '{slug}'.")
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(brand_path)
            result = photo_analysis.analyze(prod, brand)
            note = f"Saved {len(result['photos'])} photo descriptions and the overall product context. AI scripts will use both automatically."
        except (ValueError, FileNotFoundError, GeminiError) as exc:
            note = f"Photo analysis failed: {exc}"
        return redirect(url_for("product_edit", slug=slug, step="photos", notice=note))

    @app.post("/products/<slug>/photos/summary")
    def product_photo_summary_save(slug):
        prod_dir = _safe_product_dir(products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return _not_found_page(f"No product named '{slug}'.")
        try:
            photo_analysis.update_group_summary(
                prod_dir, request.form.get("group_summary", "")
            )
            note = "Saved the combined photo summary."
        except ValueError as exc:
            record_failure(exc)
            note = str(exc)
        return redirect(url_for("product_edit", slug=slug, step="photos", notice=note))

    @app.post("/products/<slug>/photos/summary/archive")
    def product_photo_summary_archive(slug):
        prod_dir = _safe_product_dir(products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return _not_found_page(f"No product named '{slug}'.")
        try:
            name = request.form.get("summary_name", "").strip()
            summary = request.form.get("group_summary", "").strip()
            if not name:
                raise ValueError("Give the photo summary a name before saving it for future use.")
            if len(name) > 80:
                raise ValueError("Photo summary names must be 80 characters or fewer.")
            if not summary:
                raise ValueError("The combined photo summary cannot be blank.")
            # Save the textarea first so one click preserves the correction
            # currently on screen as well as creating the named snapshot.
            photo_analysis.update_group_summary(prod_dir, summary)
            entry = photo_analysis.save_snapshot(prod_dir, name)
            note = f"Saved photo summary '{entry['name']}' for future use."
        except ValueError as exc:
            record_failure(exc)
            note = str(exc)
        return redirect(url_for("product_edit", slug=slug, step="photos", notice=note))

    @app.post("/products/<slug>/photos/summary/restore")
    def product_photo_summary_restore(slug):
        prod_dir = _safe_product_dir(products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return _not_found_page(f"No product named '{slug}'.")
        try:
            index = int(request.form.get("summary_pick", ""))
            entry = photo_analysis.restore_snapshot(prod_dir, index)
            note = f"Restored photo summary '{entry.get('name', 'saved summary')}'."
        except (TypeError, ValueError):
            note = "That saved photo summary could not be found."
        return redirect(url_for("product_edit", slug=slug, step="photos", notice=note))

    @app.post("/products/<slug>/photos/summary/delete")
    def product_photo_summary_delete(slug):
        prod_dir = _safe_product_dir(products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return _not_found_page(f"No product named '{slug}'.")
        try:
            index = int(request.form.get("summary_pick", ""))
            entry = photo_analysis.delete_snapshot(prod_dir, index)
            note = f"Deleted saved photo summary '{entry.get('name', 'saved summary')}'."
        except (TypeError, ValueError):
            note = "That saved photo summary could not be found."
        return redirect(url_for("product_edit", slug=slug, step="photos", notice=note))

    # ----------------------------------------------------------- stock photos

    def _stock_ctx(slug: str, form=None) -> dict:
        return dict(
            slug=slug,
            query=(form.get("query", "").strip() if form else ""),
            orientation=(form.get("orientation") if form else None) or stock.DEFAULT_ORIENTATION,
            orientations=list(stock.ORIENTATIONS),
            sources=list(stock.SOURCES),
            chosen_sources=(form.getlist("source") if form else None) or list(stock.SOURCES),
            sharp=(form.get("sharp") == "on") if form else True,
            available=stock.configured(),
            setup_help=stock.setup_help(),
            have_photos=len(_ordered_photo_names(products_root, slug)),
        )

    @app.get("/products/<slug>/photos/stock")
    def stock_find(slug):
        if not (products_root / slug / "product.yaml").exists():
            return _not_found_page(f"No product named '{slug}'.")
        return render_template("stock_photos.html", **_stock_ctx(slug))

    @app.post("/products/<slug>/photos/stock")
    def stock_search(slug):
        if not (products_root / slug / "product.yaml").exists():
            return _not_found_page(f"No product named '{slug}'.")
        ctx = _stock_ctx(slug, request.form)
        sharp = ctx["sharp"]
        results, error = [], None
        try:
            # Over-fetch when the size filter is on, so ticking "big enough"
            # still fills the screen instead of returning three photos.
            results = stock.search(
                ctx["query"], count=STOCK_COUNT * (3 if sharp else 1),
                sources=ctx["chosen_sources"], orientation=ctx["orientation"],
            )
            if sharp:
                results = stock.only_sharp(results)
            results = results[:STOCK_COUNT]
        except StockError as exc:
            record_failure(exc)
            error = str(exc)
        return render_template(
            "stock_photos.html", **ctx, results=results,
            notes=stock.review(results), searched=not error, error=error,
        )

    @app.post("/products/<slug>/photos/stock/add")
    def stock_add(slug):
        prod_dir = _safe_product_dir(products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return _not_found_page(f"No product named '{slug}'.")

        # The chosen photos travel back as the hidden fields the results page
        # rendered, and only their URLs are fetched -- never a fresh search.
        # Re-running the query here could hand back a different set than the
        # one that was ticked, and stock APIs genuinely do reorder results.
        shown = _stock_rows(request.form)
        picked = set(request.form.getlist("pick"))
        chosen = [p for p in shown if p.key in picked]
        if not chosen:
            return render_template(
                "stock_photos.html", **_stock_ctx(slug, request.form),
                results=shown, notes=stock.review(shown), searched=True,
                error="Tick the photos you want before adding them.",
            ), 400

        skipped = []
        saved = stock.download(
            chosen, prod_dir / "photos",
            on_progress=lambda photo, path, err: err and skipped.append(err),
        )
        if saved:
            stock.record_credits(prod_dir, saved, request.form.get("query", ""))
        note = (f"Added {len(saved)} photo{'s' if len(saved) != 1 else ''} to the end of the list."
                if saved else "Nothing could be downloaded.")
        if skipped:
            note += f" {len(skipped)} could not be fetched: {skipped[0]}"
        return render_template("stock_photos.html", **_stock_ctx(slug, request.form),
                               results=shown, notes=stock.review(shown), searched=True, notice=note)

    # ------------------------------------------------------------------ build

    @app.post("/collections/new")
    def collection_create():
        slugs = list(dict.fromkeys(request.form.getlist("products")))
        if len(slugs) < 2:
            return redirect(url_for("index", notice="Select at least two products for a collection reel."))
        selected = []
        try:
            for slug in slugs:
                folder = _safe_product_dir(products_root, slug)
                if folder is None:
                    raise ValueError("Invalid product selection.")
                product = Product.load(folder)
                if not product.photos:
                    raise ValueError(f"Add a photo to {product.name_en} before including it in a collection.")
                if product.collection_members or (folder / "collection.yaml").exists():
                    raise ValueError("Select individual products, rather than an existing collection.")
                selected.append(product)
            brand = Brand.load(brand_path)
        except (ValueError, FileNotFoundError) as exc:
            return redirect(url_for("index", notice=str(exc)))

        name = request.form.get("name", "").strip() or "Product collection"
        if request.form.get("choose_photos") == "1":
            return render_template("collection_photos.html", products=selected, name=name,
                                   picks={p.slug: [p.photos[0].name] for p in selected})
        photo_picks = None
        if request.form.get("photos_chosen") == "1":
            photo_picks = {p.slug: list(dict.fromkeys(request.form.getlist(f"photos_{p.slug}")))
                           for p in selected}
            for product in selected:
                picked = photo_picks[product.slug]
                available = {p.name for p in product.photos}
                if not picked or not set(picked).issubset(available):
                    return render_template("collection_photos.html", products=selected, name=name,
                                           picks=photo_picks,
                                           error=f"Choose at least one available photo for {product.name_en}."), 400

        # A self-contained draft keeps scripts and media stable if an original
        # product is edited later. Stage it outside the dashboard until complete.
        slug = "collection-" + secrets.token_hex(8)
        target = products_root / slug
        with tempfile.TemporaryDirectory(prefix="rf_collection_") as temporary:
            draft = Path(temporary)
            collections.create_draft(selected, name, draft, photo_picks=photo_picks)
            shutil.copytree(draft, target)
        return redirect(url_for("build_form", slug=slug))

    @app.get("/products/<slug>/build")
    def build_form(slug):
        prod_dir = products_root / slug
        if not (prod_dir / "product.yaml").exists():
            return _not_found_page(f"No product named '{slug}'.")
        if (prod_dir / "collection.yaml").exists():
            try:
                prod = Product.load(prod_dir)
                brand = Brand.load(brand_path)
                previews = [_preview(prod, brand, lang, copywriter.build(prod, brand, lang)) for lang in LANGS]
            except (ValueError, FileNotFoundError) as exc:
                return render_template("build.html", **_build_page_ctx(slug), error=str(exc)), 400
            return render_template("build.html", **_build_page_ctx(slug), **_preview_ctx(previews))
        return render_template("build.html", **_build_page_ctx(slug))

    def run_metadata(slug, lang, prefix=""):
        key = request.form.get(f"{prefix}run_id_{lang}") or request.form.get("run_id")
        if key and script_runs.enabled() and reviews.valid_id(key, slug, lang):
            return {"run_id": key}
        return {}

    @app.post("/products/<slug>/queue")
    @product_transaction
    def build_queue(slug):
        try:
            prod = Product.load(products_root / slug)
            brand = Brand.load(brand_path)
        except (ValueError, OSError) as exc:
            return render_template("build.html", **_build_page_ctx(slug, request.form), error=str(exc)), 400
        try:
            args = _render_args(request.form, brand, root=brand_path.parent)
            specs = request.form.getlist("build_versions")
            state = _posted_script_ctx(prod, brand, request.form)
            if state["versions"] and not specs:
                raise ValueError("Choose the versions to queue first.")
            if request.form.get("_reviewed_flow") and specs and {
                spec.partition(":")[0] for spec in specs
            } != set(request.form.getlist("lang")):
                raise ValueError("Choose the languages used by your selected versions, or change the selected versions in Script.")
            runs = []
            if specs:
                for spec in dict.fromkeys(specs):
                    lang, _, idx = spec.partition(":")
                    if lang not in LANGS or not idx.isdigit() or len(idx) > 2:
                        raise ValueError("Choose a valid script version.")
                    segments, photos = _form_rows(request.form, lang, prefix=f"ver{idx}_")
                    runs.append(dict(lang=lang, segments=[asdict(s) for s in segments or []],
                                     photos=photos or [], variant_tag=f"_v{int(idx) + 1}",
                                     writer=args.script, trace_id=getattr(segments, "trace_id", None),
                                     **run_metadata(slug, lang, f"ver{idx}_")))
            else:
                for lang in dict.fromkeys(request.form.getlist("lang") or ["hi"]):
                    segments, photos = _form_rows(request.form, lang)
                    runs.append(dict(lang=lang, segments=[asdict(s) for s in segments or []], photos=photos or [],
                                     writer=args.script, trace_id=getattr(segments, "trace_id", None),
                                     **run_metadata(slug, lang)))
            queue = app.extensions["render_queue"]
            queue.enqueue(prod, brand, args, request.form.getlist("aspect") or ["9:16"], runs)
            queue.start()
            return render_template("build.html", **_build_page_ctx(slug, request.form),
                                   **state, start_step=2, queued=True)
        except (ValueError, OSError) as exc:
            return render_template("build.html", **_build_page_ctx(slug, request.form),
                                   **_posted_script_ctx(prod, brand, request.form),
                                   start_step=2, queue_error=str(exc)), 400

    @app.post("/products/<slug>/build")
    @product_transaction
    def build_run(slug):
        prod_dir = products_root / slug
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **_build_page_ctx(slug, request.form), error=str(exc)), 400

        aspects = request.form.getlist("aspect") or ["9:16"]
        try:
            if any(value not in ASPECTS for value in aspects):
                raise ValueError("Choose a valid output shape.")
            if any(value not in LANGS for value in request.form.getlist("lang")):
                raise ValueError("Choose a valid language.")
            args = _render_args(request.form, brand, root=brand_path.parent)
        except ValueError as exc:
            return render_template("build.html", **_build_page_ctx(slug, request.form),
                                   **_posted_script_ctx(prod, brand, request.form),
                                   start_step=2, error=str(exc)), 400

        # "lang:idx" markers left behind by picking more than one version of
        # some language on the compare screen -- one video per marker, using
        # that exact version's words, rather than the usual single script.
        multi_specs = request.form.getlist("build_versions")
        state = _posted_script_ctx(prod, brand, request.form)
        if state["versions"] and not multi_specs:
            return render_template("build.html", **_build_page_ctx(slug, request.form), **state,
                                   start_step=1, error="Choose the versions to use before building."), 400
        if request.form.get("_reviewed_flow"):
            selected_langs = request.form.getlist("lang")
            if multi_specs:
                drafts = []
                version_langs = set()
                for spec in multi_specs:
                    lang, _, idx = spec.partition(":")
                    if lang not in LANGS or not idx.isdigit() or len(idx) > 2:
                        return render_template("build.html", **_build_page_ctx(slug, request.form), **state,
                                               start_step=1, error="Choose a valid script version."), 400
                    version_langs.add(lang)
                    drafts.append(_form_rows(request.form, lang, prefix=f"ver{idx}_")[0])
                complete = version_langs == set(selected_langs) and all(drafts)
            else:
                complete = bool(selected_langs) and all(_form_rows(request.form, lang)[0] for lang in selected_langs)
            if not complete:
                return render_template("build.html", **_build_page_ctx(slug, request.form), **state,
                                       start_step=1, error="Write and review a script for every selected language and version before building."), 400
        if multi_specs:
            written, error = [], None
            try:
                for spec in multi_specs:
                    lang, _, idx = spec.partition(":")
                    if lang not in LANGS or not idx.isdigit():
                        raise ValueError("That script version is invalid. Choose your versions again.")
                    segs, pics = _form_rows(request.form, lang, prefix=f"ver{idx}_")
                    if not segs:
                        continue
                    args.run_id = run_metadata(slug, lang, f"ver{idx}_").get("run_id")
                    written += pipeline_build.build_one(
                        prod, brand, lang, aspects, out_root, args,
                        segments=segs, photo_names=pics, variant_tag=f"_v{int(idx) + 1}",
                    )
            except (TTSError, RenderError, ValueError, FileNotFoundError, GeminiError, LocalLLMError, HostedScriptError) as exc:
                record_failure(exc)
                error = str(exc)
            return render_template(
                "build.html", **_build_page_ctx(slug, request.form), error=error,
                **state, build_warnings=args.warnings,
                # Every variant of the same product+lang shares one caption
                # file (its text never depends on which script was used), so
                # a multi-video build "writes" it several times over --
                # dedupe rather than list it once per video in "Done.".
                **_result_ctx(out_root, slug, written),
            )

        langs = request.form.getlist("lang") or ["hi"]
        # A script edited on the page wins over the writer: render these exact
        # words. Anything not edited (a language never previewed) is written
        # fresh as before.
        edited = {lang: _form_rows(request.form, lang) for lang in langs}
        if any(request.form.getlist(f"seg_vo_{lang}") and not segs
               for lang, (segs, _pics) in edited.items()):
            return render_template("build.html", **_build_page_ctx(slug, request.form), **state,
                                   start_step=1, error="Add at least one spoken line for each selected language."), 400

        written, error = [], None
        try:
            research_note = research_instructions(slug, request.form)
            if research_note and args.script == "template" and any(not segs for segs, _ in edited.values()):
                raise ValueError("Choose an AI writer to use this research brief, or uncheck Use this brief.")
            args.steer += research_note
            for lang in langs:
                segs, pics = edited.get(lang, (None, None))
                args.run_id = run_metadata(slug, lang).get("run_id")
                written += pipeline_build.build_one(
                    prod, brand, lang, aspects, out_root, args,
                    segments=segs, photo_names=pics,
                )
        except (TTSError, RenderError, ValueError, FileNotFoundError, GeminiError, LocalLLMError, HostedScriptError) as exc:
            record_failure(exc)
            error = str(exc)

        # Keep every draft, including unchecked languages and unfinished rows.
        # Rendering filters empty lines, but that must not discard editor state.
        return render_template(
            "build.html", **_build_page_ctx(slug, request.form),
            **state, build_warnings=args.warnings,
            error=error, **_result_ctx(out_root, slug, written),
        )

    @app.post("/products/<slug>/preview")
    def reel_preview(slug):
        """Render the current draft for playback without replacing final exports."""
        if not (products_root / slug / "product.yaml").exists():
            return {"error": "No such product."}, 404
        try:
            prod = Product.load(products_root / slug)
            brand = Brand.load(brand_path)
            lang = request.form.get("preview_lang", "")
            aspect = request.form.get("preview_aspect", "9:16")
            if lang not in LANGS or aspect not in ASPECTS:
                raise ValueError("Choose a valid preview language and shape.")
            words = request.form.getlist(f"seg_vo_{lang}")
            if not words or any(not line.strip() for line in words):
                raise ValueError("Write the script first. Fill in or remove empty scenes before previewing.")
            segments, pics = _form_rows(request.form, lang)
            available = {p.name for p in prod.photos}
            if not pics or any(name not in available for name in pics):
                raise ValueError("Choose an available picture for every scene before previewing.")
            args = _render_args(request.form, brand, root=brand_path.parent)
            if args.tts not in TTS_CHOICES:
                raise ValueError("Choose a valid voice provider before previewing.")
            args.preview = True
            args.preview_results = []
            args.preset, args.crf = "ultrafast", 26
            with PreviewCache(out_root / slug).job() as preview_root:
                pipeline_build.build_one(prod, brand, lang, [aspect], preview_root, args,
                          segments=segments, photo_names=pics)
                if not args.preview_results:
                    raise RenderError("The preview did not produce a video. Please try again.")
                result = args.preview_results[0]
                filename = result["path"].relative_to(out_root.resolve() / slug).as_posix()
            return {"url": url_for("output_file", slug=slug, filename=filename),
                    "scenes": result["scenes"], "lang": lang, "aspect": aspect}
        except (TTSError, RenderError, ValueError, OSError, GeminiError, LocalLLMError, HostedScriptError) as exc:
            record_failure(exc)
            return {"error": str(exc)}, 400

    @app.post("/products/<slug>/preview/clear")
    def preview_clear(slug):
        return PreviewCache(out_root / slug).clear()

    def start_review(prod, brand, args, langs, research_note, *, variants=False):
        if _safe_product_dir(products_root, prod.slug) != prod.dir or args.script not in SCRIPT_CHOICES:
            raise ValueError("Choose a valid product and script writer.")
        drafts = []
        fields = ("aspect", "steer", "tts", "voice_rate", "voice_delivery", "preset", "template",
                  "visual_effects", "effect_strength", "no_music", "whatsapp_safe", "research_brief_id", "use_research")
        settings = {k: request.form.getlist(k) for k in fields if k in request.form}
        settings["script"] = [args.script]
        for lang in dict.fromkeys(langs):
            if lang not in LANGS:
                raise ValueError("Choose a valid language.")
            previous, pics = _form_rows(request.form, lang)
            if previous:
                for field in ("seg_role", "seg_vo", "seg_photo", "seg_overlay", "script_trace_id"):
                    name = f"{field}_{lang}"
                    settings[name] = request.form.getlist(name)
            if prod.collection_members:
                pics = collections.scene_photos(prod, pics)
            target = request.form.get("rewrite_lang")
            if not variants and previous and (request.form.get("write_missing") or target and target != lang):
                drafts.append((lang, 0, pics, lambda rows=previous: rows))
                continue
            options = replace(args)
            source = _rewrite_context(prod, lang, options, request.form, previous)
            options.steer += research_note
            count = VARIANT_COUNT if variants and not source.script_override(lang) else 1
            for idx in range(count):
                if variants and args.script == "template":
                    source = replace(source, seed=zlib.crc32(f"{prod.slug}-variant-{idx}".encode()))
                drafts.append((lang, idx, pics, partial(scripting_service.build_segments, source, brand, lang, options)))
        key = reviews.start(prod, brand, args.script, settings, drafts)
        return redirect(url_for("script_run", key=key), code=303)

    @app.get("/script-runs/<key>")
    def script_run(key):
        group = reviews.group(key) if script_runs.enabled() else []
        if not group:
            return _not_found_page("This script review has expired or is unavailable.")
        slug = group[0]["slug"]
        folder = _safe_product_dir(products_root, slug)
        if not folder or not folder.is_dir():
            return _not_found_page("This product is no longer available.")
        prod = Product.load(folder)
        running = any(row["status"] == "running" for row in group)
        choices = {}
        for row in group:
            if row.get("segments"):
                row["lines"] = _rows(prod, [Segment(**s) for s in row["segments"]], row["photos"])
                if row["status"] == "needs_review":
                    choices.setdefault(row["lang"], row["variant"])
        headers = {"Cache-Control": "no-store"}
        if running:
            headers["Refresh"] = "2"
        restore = [lang for lang in LANGS if group[0]["settings"].get(f"seg_vo_{lang}")]
        return render_template("script_run.html", slug=slug, runs=group, running=running, restore=restore,
                               choices=choices, settings=group[0]["settings"], batch=group[0]["batch"]), 200, headers

    @app.post("/products/<slug>/script")
    def script_preview(slug):
        prod_dir = products_root / slug
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **_build_page_ctx(slug, request.form), error=str(exc)), 400

        langs = request.form.getlist("lang") or ["hi"]
        args = WriterOptions(
            root=brand_path.parent, script=_selected_script_writer(request.form),
            steer=request.form.get("steer", ""),
        )

        previews, error = [], None
        try:
            research_note = research_instructions(slug, request.form)
            if research_note and args.script == "template":
                raise ValueError("Choose an AI writer to use this research brief, or uncheck Use this brief.")
            if script_runs.enabled():
                return start_review(prod, brand, args, langs, research_note, variants=False)
            for lang in langs:
                previous, kept = _form_rows(request.form, lang)
                target_lang = request.form.get("rewrite_lang", "")
                if previous and (request.form.get("write_missing") or (target_lang and target_lang != lang)):
                    previews.append(_preview(prod, brand, lang, previous, kept))
                    continue
                rewrite_prod = _rewrite_context(prod, lang, args, request.form, previous)
                args.steer += research_note
                segments = scripting_service.build_segments(rewrite_prod, brand, lang, args)
                # A fresh draft has no photo choices of its own, but the ones
                # already on screen were deliberate -- carry them across by
                # position so asking for new words doesn't silently reshuffle
                # the pictures too.
                _prev, kept = _form_rows(request.form, lang)
                previews.append(_preview(prod, brand, lang, segments,
                    collections.scene_photos(prod, kept) if prod.collection_members else kept))
        except (ValueError, GeminiError, LocalLLMError, HostedScriptError) as exc:
            record_failure(exc)
            error = str(exc)
            # Keep the posted draft, including unfinished scenes. If this was
            # first-time generation, retain languages that already succeeded.
            completed = {preview["lang"]: preview for preview in previews}
            previews = []
            for lang in langs:
                segs, pics = _form_rows(request.form, lang, preserve_edits=True)
                if segs:
                    previews.append(_preview(prod, brand, lang, segs, pics))
                elif lang in completed:
                    previews.append(completed[lang])

        return render_template(
            "build.html", **_build_page_ctx(slug, request.form),
            **_preview_ctx(previews, request.form), error=error,
        )

    @app.post("/products/<slug>/script/variants")
    def script_variants(slug):
        prod_dir = products_root / slug
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **_build_page_ctx(slug, request.form), error=str(exc)), 400

        langs = request.form.getlist("lang") or ["hi"]
        args = WriterOptions(
            root=brand_path.parent, script=_selected_script_writer(request.form),
            steer=request.form.get("steer", ""),
        )

        versions, error = {}, None
        try:
            research_note = research_instructions(slug, request.form)
            if research_note and args.script == "template":
                raise ValueError("Choose an AI writer to use this research brief, or uncheck Use this brief.")
            if script_runs.enabled():
                return start_review(prod, brand, args, langs, research_note, variants=True)
            for lang in langs:
                previous, pics = _form_rows(request.form, lang)
                rewrite_prod = _rewrite_context(prod, lang, args, request.form, previous)
                args.steer += research_note
                drafts = scripting_service.build_segment_variants(rewrite_prod, brand, lang, args, n=VARIANT_COUNT)
                versions[lang] = [_rows(prod, segs,
                    collections.scene_photos(prod, pics) if prod.collection_members else pics) for segs in drafts]
        except (ValueError, GeminiError, LocalLLMError, HostedScriptError) as exc:
            record_failure(exc)
            error = str(exc)

        return render_template(
            "build.html", **_build_page_ctx(slug, request.form),
            **_preview_ctx([
                _preview(prod, brand, lang, segs, pics)
                for lang in langs
                for segs, pics in [_form_rows(request.form, lang, preserve_edits=True)] if segs
            ] if error else [], request.form), versions={} if error else versions, error=error,
        )

    @app.post("/products/<slug>/script/pick")
    def script_pick(slug):
        prod_dir = products_root / slug
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **_build_page_ctx(slug, request.form), error=str(exc)), 400

        # pick_<lang> is now a checkbox group, so more than one version of the
        # same language can come back -- collect everything picked before
        # deciding which of the two very different outcomes this leads to.
        langs = request.form.getlist("lang") or ["hi"]
        picks: dict[str, list] = {}
        for lang in langs:
            for idx in request.form.getlist(f"pick_{lang}"):
                if not idx.isdigit():
                    continue
                segs, pics = _form_rows(request.form, lang, prefix=f"ver{idx}_")
                if segs:
                    picks.setdefault(lang, []).append((idx, segs, pics))

        if not picks or any(lang not in picks for lang in langs):
            return render_template(
                "build.html", **_build_page_ctx(slug, request.form),
                **_posted_script_ctx(prod, brand, request.form), start_step=1,
                review_batch=request.form.get("review_batch"),
                error="Choose at least one version for each selected language.",
            ), 400

        review = {}
        multiple = any(len(entries) > 1 for entries in picks.values())
        if not request.form.get("review_batch"):
            review["run_fields"] = {
                (f"ver{idx}_" if multiple else "") + f"run_id_{lang}": linked
                for lang, entries in picks.items() for idx, _, _ in entries
                if (linked := run_metadata(slug, lang, f"ver{idx}_").get("run_id"))
            }
        elif script_runs.enabled():
            selected = {(lang, idx): (segs, pics) for lang, entries in picks.items() for idx, segs, pics in entries}
            try:
                states = reviews.approve(request.form["review_batch"], prod, brand, selected)
            except ValueError as exc:
                review["error"] = str(exc)
            else:
                review["run_fields"] = {
                    (f"ver{idx}_" if multiple else "") + f"run_id_{lang}": state["run_id"]
                    for (lang, idx), state in zip(selected, states)
                }
                notices = []
                for state in states:
                    if state.get("notice"):
                        notices.append(state["notice"])
                    notices.extend(issue["message"] for issue in state["fact_issues"])
                review["review_notices"] = list(dict.fromkeys(notices))

        if multiple:
            # Two or more versions of some language were picked: there is no
            # single "the script" to drop into the editor, so this becomes a
            # build-several-videos job instead -- one video per version,
            # carried through as its own set of hidden fields.
            multi = [
                {"lang": lang, "idx": idx, "version": int(idx) + 1,
                 "segments": _rows(prod, segs, pics)}
                for lang, entries in picks.items() for idx, segs, pics in entries
            ]
            return render_template(
                "build.html", **_build_page_ctx(slug, request.form),
                **_preview_ctx([], request.form), multi=multi, **review,
            )

        # The common case -- exactly one version per language -- keeps
        # today's behaviour: it becomes the single editable working script.
        previews = [
            _preview(prod, brand, lang, segs, pics)
            for lang, entries in picks.items() for _idx, segs, pics in entries
        ]
        return render_template(
            "build.html", **_build_page_ctx(slug, request.form),
            **_preview_ctx(previews, request.form), **review,
        )

    @app.post("/products/<slug>/script/compare")
    def script_compare(slug):
        """Return selected versions to the picker, retaining edits and media."""
        try:
            prod = Product.load(products_root / slug)
            brand = Brand.load(brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **_build_page_ctx(slug, request.form), error=str(exc)), 400
        restored = request.form.copy()
        specs = restored.poplist("build_versions")
        for lang in LANGS:
            restored.setlist(f"pick_{lang}", [spec.partition(":")[2] for spec in specs if spec.partition(":")[0] == lang])
        return render_template("build.html", **_build_page_ctx(slug, restored),
                               **_posted_script_ctx(prod, brand, restored), start_step=1)

    @app.post("/products/<slug>/script/save")
    def script_save(slug):
        prod_dir = products_root / slug
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **_build_page_ctx(slug, request.form), error=str(exc)), 400

        langs = request.form.getlist("lang") or ["hi"]
        edited = {lang: _form_rows(request.form, lang) for lang in langs}
        name = request.form.get("save_name", "").strip()

        specs = request.form.getlist("build_versions")
        if specs:
            runs, error = [], None
            for spec in dict.fromkeys(specs):
                lang, _, idx = spec.partition(":")
                if lang not in LANGS or not idx.isdigit() or len(idx) > 2:
                    error = "Choose a valid script version."
                    break
                segs, pics = _form_rows(request.form, lang, prefix=f"ver{idx}_")
                if not segs:
                    error = "Add at least one spoken line to every selected version before saving."
                    break
                runs.append((lang, idx, segs, pics))
            if not name:
                error = "Give the scripts a name before saving."
            if not error:
                try:
                    _save_scripts(products_root, slug,
                                  [(lang, f"{name} / Version {int(idx) + 1}", segs, pics) for lang, idx, segs, pics in runs],
                                  writer=_selected_script_writer(request.form),
                                  instructions=request.form.get("steer", "").strip())
                except OSError as exc:
                    record_failure(exc)
                    error = "Could not save the scripts. Your draft is still here. Check folder permissions or free disk space, then try again."
            return render_template("build.html", **_build_page_ctx(slug, request.form),
                                   **_posted_script_ctx(prod, brand, request.form), start_step=1,
                                   save_error=error, script_saved=name if not error else None)

        error = None
        if not name:
            error = "Give the script a name before saving."
        elif not any(segs for segs, _ in edited.values()):
            error = "There is nothing to save yet."
        else:
            try:
                _save_scripts(products_root, slug,
                              [(lang, name, segs, pics) for lang, (segs, pics) in edited.items() if segs],
                              writer=_selected_script_writer(request.form),
                              instructions=request.form.get("steer", "").strip())
            except OSError as exc:
                record_failure(exc)
                error = "Could not save the script. Your draft is still here. Check folder permissions or free disk space, then try again."

        previews = [
            _preview(prod, brand, lang, segs, pics)
            for lang, (segs, pics) in edited.items() if segs
        ]
        return render_template(
            "build.html", **_build_page_ctx(slug, request.form),
            **(_posted_script_ctx(prod, brand, request.form) if error else _preview_ctx(previews, request.form)),
            start_step=1,
            error=(None if previews else error),
            save_error=(error if previews else None),
            script_saved=(name if not error else None),
        )

    @app.post("/products/<slug>/script/load")
    def script_load(slug):
        prod_dir = products_root / slug
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **_build_page_ctx(slug, request.form), error=str(exc)), 400

        # "lang:index" -- same shape as build_versions/pick_<lang>, so one
        # button carries both pieces the route needs.
        lang, _, idx_text = request.form.get("load_pick", "").partition(":")
        saved = _load_saved_scripts(products_root, slug).get(lang, [])
        try:
            if lang not in LANGS or not idx_text.isdigit():
                raise ValueError("Invalid saved script selection")
            entry = saved[int(idx_text)]
        except (ValueError, IndexError):
            return render_template(
                "build.html", **_build_page_ctx(slug, request.form),
                **_posted_script_ctx(prod, brand, request.form), start_step=1,
                error="That saved script could not be found — it may already have been deleted.",
            ), 400

        rows = entry.get("segments", [])
        segs = [
            Segment(s.get("role") or "custom", s.get("vo", ""), s.get("overlay", ""))
            for s in rows
        ]
        if trace_id := fact_check.clean_trace_id(entry.get("trace_id")):
            segs = scripting_service.ScriptDraft(segs, trace_id)
        pics = [s.get("photo", "") for s in rows]
        previews = [_preview(prod, brand, lang, segs, pics)]
        restored = request.form.copy()
        restored.setlist("lang", [lang])
        restored["script"] = entry.get("writer") or "template"
        restored.pop("rewrite_writer", None)
        restored["steer"] = entry.get("instructions", "")
        return render_template(
            "build.html", **_build_page_ctx(slug, restored),
            **_preview_ctx(previews, restored), start_step=1,
        )

    @app.post("/products/<slug>/script/clear")
    def script_clear(slug):
        prod_dir = _safe_product_dir(products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return _not_found_page("No such product.")
        return render_template(
            "build.html", **_build_page_ctx(slug, request.form),
            previews=[], steer="", start_step=1, script_cleared=True,
        )

    @app.post("/products/<slug>/script/saved/clear", endpoint="script_saved_clear")
    @app.post("/products/<slug>/script/saved/delete")
    def script_saved_delete(slug):
        prod_dir = _safe_product_dir(products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return _not_found_page("No such product.")
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **_build_page_ctx(slug, request.form),
                                   start_step=1, error=str(exc)), 400

        # Deleting a library entry must not discard the separate working draft.
        state = _posted_script_ctx(prod, brand, request.form)
        clear_all = request.endpoint == "script_saved_clear"
        error = None
        deleted = False
        try:
            if clear_all:
                saved_path = _saved_scripts_path(products_root, slug)
                with file_lock(saved_path):
                    if saved_path.exists():
                        write_yaml(saved_path, {})
                deleted = True
            else:
                lang, _, idx_text = request.form.get("delete_pick", "").partition(":")
                deleted = lang in LANGS and idx_text.isdigit() and _delete_saved_script(
                    products_root, slug, lang, int(idx_text))
                if not deleted:
                    error = "That saved script could not be found — it may already have been deleted."
        except OSError as exc:
            record_failure(exc)
            error = "Could not update the saved scripts. Check the error log and try again."
        return render_template(
            "build.html", **_build_page_ctx(slug, request.form), **state,
            start_step=1, saved_scripts_open=True, script_deleted=bool(deleted) and not clear_all,
            scripts_cleared=bool(deleted) and clear_all, saved_error=error,
        )

    @app.get("/out/<slug>/<path:filename>")
    def output_file(slug, filename):
        out_dir = _safe_child_dir(out_root, slug)
        if out_dir is None:
            return "No such output folder.", 404
        return send_from_directory(out_dir, filename)

    @app.post("/outputs/reveal")
    def outputs_reveal():
        payload = request.get_json(silent=True) or {}
        slug, filename = payload.get("slug", ""), payload.get("filename")
        folder = _safe_child_dir(out_root, slug) if isinstance(slug, str) else None
        if folder is None:
            return {"ok": False, "error": "Invalid output folder."}, 400
        target = folder
        if filename is not None:
            if (not isinstance(filename, str) or not filename or Path(filename).name != filename
                    or filename in {".", ".."} or "/" in filename or "\\" in filename):
                return {"ok": False, "error": "Invalid filename."}, 400
            target = (folder / filename).resolve()
            if target.parent != folder.resolve():
                return {"ok": False, "error": "Invalid filename."}, 400
            if not target.is_file():
                return {"ok": False, "error": "Output file not found."}, 404
        if not folder.is_dir():
            return {"ok": False, "error": "Output folder not found."}, 404
        if app.testing:
            return {"ok": True, "path": str(target)}
        try:
            if sys.platform == "win32":
                command = ["explorer", f"/select,{target}"] if filename else ["explorer", str(target)]
            elif sys.platform == "darwin":
                command = ["open", "-R", str(target)] if filename else ["open", str(target)]
            else:
                command = ["xdg-open", str(folder)]
            subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            # Headless local servers still return the location for manual access.
            pass
        return {"ok": True, "path": str(target)}

    @app.post("/products/batch-queue")
    def batch_queue():
        data = request.get_json(silent=True) or {}
        slugs, langs = data.get("slugs", []), data.get("langs", ["hi"])
        writer = data.get("writer", "template")
        if (not isinstance(slugs, list) or not isinstance(langs, list)
                or not all(x in LANGS for x in langs) or writer not in SCRIPT_CHOICES):
            return {"ok": False, "queued": [], "errors": [{"error": "Choose valid products, writer, and languages."}]}, 400
        queued, errors = [], []
        brand = Brand.load(brand_path)
        args = RenderOptions(
            root=brand_path.parent, tts=brand.default_tts, voice_rate="", voice_delivery=brand.voice_delivery,
            preset="medium", no_music=False, script=writer, steer="",
            template=data.get("template") or None,
            visual_effects="none", effect_strength=.7, keep_temp=False,
        )
        queue = app.extensions["render_queue"]
        for slug in dict.fromkeys(slugs):
            prod_dir = _safe_product_dir(products_root, slug) if isinstance(slug, str) else None
            if prod_dir is None:
                errors.append({"slug": slug, "error": "Invalid product."}); continue
            try:
                prod = Product.load(prod_dir)
                segments_by_lang = {lang: scripting_service.build_segments(prod, brand, lang, args) for lang in langs}
                photos = [p.name for p in prod.default_photos]
                if not photos:
                    raise ValueError("Add at least one product photo before queuing.")
                runs = [
                    dict(
                        lang=lang,
                        segments=[asdict(s) for s in segments_by_lang[lang]],
                        photos=[photos[i % len(photos)] for i in range(len(segments_by_lang[lang]))],
                        writer=writer,
                        trace_id=getattr(segments_by_lang[lang], "trace_id", None),
                    )
                    for lang in langs
                ]
                queue.enqueue(prod, brand, args, ["9:16"], runs)
                queued.append(slug)
            except (ValueError, OSError, GeminiError, LocalLLMError, HostedScriptError) as exc:
                errors.append({"slug": slug, "error": str(exc)})
        if queued:
            queue.start()
        return {"ok": not errors, "queued": queued, "errors": errors}

    @app.post("/products/<slug>/script/hooks")
    def script_hooks(slug):
        data = request.get_json(silent=True) or {}
        lang, count = data.get("lang", "hi"), data.get("count", 3)
        if lang not in LANGS or type(count) is not int or not 1 <= count <= 5:
            return {"ok": False, "error": "Choose a valid language and hook count."}, 400
        try:
            existing = data.get("segments", [])
            if not isinstance(existing, list) or len(existing) > 20:
                return {"ok": False, "error": "Choose valid body scenes."}, 400
            body = "\n".join(str(item.get("voice", ""))[:1000] for item in existing if isinstance(item, dict))[:4000]
            prod, brand = Product.load(products_root / slug), Brand.load(brand_path)
            args = WriterOptions(
                root=brand_path.parent, script=data.get("writer", "template"),
                steer=("Write distinct opening hooks that lead naturally into these existing body scenes:\n" + body if body else ""),
            )
            drafts = scripting_service.build_segment_variants(prod, brand, lang, args, n=max(count, 3))
            hooks = []
            for draft in drafts:
                hook = next((s for s in draft if s.role == "hook"), None)
                if hook:
                    hooks.append({"voice": hook.vo, "on_screen": hook.overlay})
                if len(hooks) >= count: break
            return {"ok": True, "hooks": hooks}
        except (FileNotFoundError, ValueError, GeminiError, LocalLLMError, HostedScriptError) as exc:
            return {"ok": False, "error": str(exc)}, 400

    @app.post("/brand/voice-sample")
    def voice_sample():
        data = request.get_json(silent=True) or {}
        lang = data.get("lang", "hi")
        if lang not in LANGS:
            return {"ok": False, "error": "Choose hi or en."}, 400
        try:
            brand = Brand.load(brand_path)
            cache = brand_path.parent / ".voice-preview-cache"
            cache.mkdir(parents=True, exist_ok=True)
            sentence = "नमस्ते, हमारे उत्पाद की खासियत जानिए।" if lang == "hi" else "Discover what makes our product special."
            provider = data.get("provider", "edge")
            voice_name = data.get("voice") or getattr(brand, f"voice_{lang}")
            rate = data.get("rate") or getattr(brand, f"rate_{lang}")
            digest = hashlib.sha256(f"{sentence}|{provider}|{voice_name}|{rate}".encode()).hexdigest()[:24]
            filename = digest + ".mp3"
            target = cache / filename
            if not target.exists():
                with tempfile.TemporaryDirectory(prefix="sample-", dir=cache) as temporary:
                    clips = rf_voice.synthesize([sentence], lang, voice_name, rate, Path(temporary), backend=provider,
                        gemini_voice=brand.gemini_voice, gemini_model=brand.gemini_tts_model,
                        elevenlabs_voice=getattr(brand, f"elevenlabs_voice_{lang}"),
                        elevenlabs_model=brand.elevenlabs_model)
                    if not clips:
                        raise TTSError("The voice provider returned no audio.")
                    shutil.copyfile(clips[0].path, target)
            return {"ok": True, "url": url_for("voice_sample_file", filename=filename)}
        except (OSError, ValueError, TTSError) as exc:
            return {"ok": False, "error": str(exc)}, 400

    @app.get("/brand/voice-sample/<filename>")
    def voice_sample_file(filename):
        if not re.fullmatch(r"[a-f0-9]{24}\.mp3", filename):
            return {"error": "Not found."}, 404
        return send_from_directory(brand_path.parent / ".voice-preview-cache", filename)


    # ------------------------------------------------------ voice audition

    @app.post("/products/<slug>/tts-sample")
    def tts_sample(slug):
        """Speak one script line with the chosen voice settings, before a build.

        Cached by everything that changes the audio, so pressing Listen again
        (or on an unchanged line) never bills a cloud voice twice."""
        if _safe_product_dir(products_root, slug) is None or not (products_root / slug / "product.yaml").is_file():
            return {"ok": False, "error": "No such product."}, 404
        data = request.get_json(silent=True) if request.is_json else None
        data = data if isinstance(data, dict) else request.form
        text = str(data.get("text") or "").strip()
        lang = str(data.get("lang") or "")
        backend = str(data.get("tts") or "")
        rate = str(data.get("voice_rate") or "")
        delivery = str(data.get("voice_delivery") or "").strip()
        if not 1 <= len(text) <= TTS_SAMPLE_MAX_CHARS:
            return {"ok": False, "error": f"Write a line of 1 to {TTS_SAMPLE_MAX_CHARS} characters to listen to."}, 400
        if lang not in LANGS:
            return {"ok": False, "error": "Choose a valid language."}, 400
        if backend not in TTS_CHOICES:
            return {"ok": False, "error": "Choose a valid voice."}, 400
        if rate not in VOICE_RATES:
            return {"ok": False, "error": "Choose a valid speaking pace."}, 400
        if len(delivery) > 1500:
            return {"ok": False, "error": "Keep voice delivery instructions under 1500 characters."}, 400
        try:
            brand = Brand.load(brand_path)
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}, 400
        try:
            path = _tts_sample(brand, brand_path.parent / ".tts-sample-cache", text, lang, backend,
                               rate, delivery)
        except TTSError as exc:
            record_failure(exc)
            return {"ok": False, "error": str(exc)}, 502
        except OSError as exc:
            record_failure(exc)
            return {"ok": False, "error": "Could not save the voice sample. Check disk space."}, 500
        response = send_from_directory(path.parent, path.name, mimetype=rf_voice.MEDIA_TYPES[path.suffix],
                                       max_age=0, conditional=False)
        response.headers["Cache-Control"] = "no-store"
        return response

    # ------------------------------------------------------ fact guardrail

    @app.post("/products/<slug>/fact-check")
    def script_fact_check(slug):
        """Advisory claim check for the script rows of one language, as JSON.

        The build page posts only that language's seg_* fields; rows are read
        with preserve_edits so issue scene numbers match the rows on screen."""
        if _safe_product_dir(products_root, slug) is None:
            return {"error": "No such product."}, 404
        lang = request.form.get("lang", "")
        if lang not in LANGS:
            return {"error": "Choose a valid language."}, 400
        try:
            prod = Product.load(products_root / slug)
            brand = Brand.load(brand_path)
        except FileNotFoundError:
            return {"error": "No such product."}, 404
        except (ValueError, OSError) as exc:
            return {"error": str(exc)}, 400
        segments, _photos = _form_rows(request.form, lang, preserve_edits=True)
        return fact_check.check_script(prod, brand, segments or [], lang)

    # ------------------------------------------- reopen a queued render's inputs

    def open_build_editor(slug, form, **extra):
        """Render the build editor from posted-style fields without saving
        anything: used to reopen a render job's exact recipe. product.yaml is
        only read."""
        prod = Product.load(products_root / slug)
        brand = Brand.load(brand_path)
        return render_template("build.html", **_build_page_ctx(slug, form),
                               **_posted_script_ctx(prod, brand, form), start_step=1, **extra)

    app.extensions["open_build_editor"] = open_build_editor

    @app.post("/products/<slug>/build/delete")
    def output_delete(slug):
        out_dir = _safe_child_dir(out_root, slug)
        if out_dir is None:
            return "No such output folder.", 404
        deleted, failed = [], []
        for name in request.form.getlist("delete_file"):
            # Same containment check as deleting a product photo: resolve
            # against the safe filename, then require it actually lands
            # inside this product's own output folder before touching disk.
            target = out_dir / secure_filename(name)
            if not (target.exists() and target.is_file() and target.parent == out_dir):
                continue
            try:
                target.unlink()
                deleted.append(target.name)
            except OSError:
                # Windows refuses to delete a file that something still has
                # open -- most often the video itself, still loaded in a
                # player or a browser tab that streamed it a moment ago.
                # That's routine, not a bug, so it gets a plain message
                # here rather than a 500.
                failed.append(target.name)
        state = {}
        try:
            state = _posted_script_ctx(Product.load(products_root / slug), Brand.load(brand_path), request.form)
        except (ValueError, OSError):
            pass
        return render_template(
            "build.html", **_build_page_ctx(slug, request.form), **state,
            just_deleted=deleted, delete_failed=failed,
        )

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

    return app


# ----------------------------------------------------------------- internals


def _render_args(form, brand, *, root: Path | None = None):
    """Share voice and appearance settings between previews and final builds."""
    for key, choices, default in (
        ("tts", TTS_CHOICES, brand.default_tts),
        ("preset", PRESETS, "medium"),
        ("template", [""] + rf_templates.available(), ""),
        ("visual_effects", rf_effects.PRESETS, "none"),
    ):
        if form.get(key, default) not in choices:
            raise ValueError(f"Choose a valid {key} option.")
    return RenderOptions(
        root=root, tts=form.get("tts", brand.default_tts),
        voice_rate=form.get("voice_rate", "") if form.get("voice_rate", "") in VOICE_RATES else "",
        voice_delivery=form.get("voice_delivery", brand.voice_delivery).strip()[:1500],
        preset=form.get("preset", "medium"), no_music=form.get("no_music") == "on",
        whatsapp_safe=form.get("whatsapp_safe") == "on",
        script=_selected_script_writer(form), steer=form.get("steer", ""),
        template=form.get("template") or None,
        visual_effects=form.get("visual_effects", "none"),
        effect_strength=rf_effects.parse_strength(form.get("effect_strength", "0.7")),
        keep_temp=False, warnings=[],
    )


def _tts_sample(brand: Brand, cache: Path, text: str, lang: str, backend: str,
                rate: str, delivery: str) -> Path:
    """The cached audio for one line, synthesising it only on a cache miss.

    The key covers every input that changes the sound -- including the voice
    and model the brand currently names for this backend, so changing the
    brand's voice is a miss, not a stale hit. No key or URL goes into it."""
    rate = rate or brand.rate(lang)
    delivery = delivery or brand.voice_delivery or rf_voice.DEFAULT_DELIVERY
    identity = {
        "edge": [brand.voice(lang)],
        "gemini": [brand.gemini_voice, brand.gemini_tts_model],
        "elevenlabs": [getattr(brand, f"elevenlabs_voice_{lang}", ""), brand.elevenlabs_model],
    }.get(backend, [])
    digest = hashlib.sha256(json.dumps(
        [text, lang, backend, identity, rate, delivery], ensure_ascii=False).encode("utf-8")).hexdigest()
    cache.mkdir(parents=True, exist_ok=True)
    for suffix in rf_voice.MEDIA_TYPES:
        hit = cache / (digest + suffix)
        if hit.is_file() and hit.stat().st_size:
            return hit
    with tempfile.TemporaryDirectory(prefix=".sample-", dir=cache) as temporary:
        clip = rf_voice.synthesize_line(
            text, lang, brand.voice(lang), rate, Path(temporary), backend,
            gemini_voice=brand.gemini_voice, gemini_model=brand.gemini_tts_model,
            elevenlabs_voice=getattr(brand, f"elevenlabs_voice_{lang}", ""),
            elevenlabs_model=brand.elevenlabs_model, delivery=delivery,
        )
        suffix = clip.path.suffix.lower()
        if suffix not in rf_voice.MEDIA_TYPES:
            raise TTSError(f"The voice provider returned an unsupported audio type ({suffix or 'none'}).")
        target = cache / (digest + suffix)
        os.replace(clip.path, target)
    _prune_samples(cache)
    return target


def _prune_samples(cache: Path, keep: int = TTS_SAMPLE_CACHE_FILES) -> None:
    files = sorted((p for p in cache.iterdir() if p.is_file() and p.suffix in rf_voice.MEDIA_TYPES),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[keep:]:
        try:
            old.unlink()
        except OSError:
            pass  # still being streamed on Windows; the next prune gets it


def _stage_catalog(folder: Path, text: str) -> str:
    """Keep a previewed catalog under its SHA-256 until it is confirmed.
    Old previews are pruned (a day, and never more than 20 kept)."""
    folder.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    token = hashlib.sha256(data).hexdigest()
    # Bytes, not text mode: newline translation would change the hash.
    temp = folder / f".{token}.{secrets.token_hex(4)}.tmp"
    temp.write_bytes(data)
    os.replace(temp, folder / f"{token}.csv")
    staged = sorted(folder.glob("*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
    for i, old in enumerate(staged):
        if i >= 20 or time.time() - old.stat().st_mtime > 86400:
            old.unlink(missing_ok=True)
    return token


def _staged_catalog(folder: Path, token: str):
    if not re.fullmatch(r"[0-9a-f]{64}", token or ""):
        return None
    path = folder / f"{token}.csv"
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return text if hashlib.sha256(text.encode("utf-8")).hexdigest() == token else None


def _try_load_brand(brand_path: Path):
    if not brand_path.exists():
        return None, "No brand.yaml found yet."
    try:
        return Brand.load(brand_path), None
    except (ValueError, FileNotFoundError) as exc:
        return None, str(exc)


def _list_products(products_root: Path):
    products, errors = [], []
    if not products_root.exists():
        return products, errors
    for d in sorted(p for p in products_root.iterdir() if p.is_dir()):
        if not (d / "product.yaml").exists():
            continue
        try:
            products.append(Product.load(d))
        except (ValueError, FileNotFoundError) as exc:
            errors.append((d.name, str(exc)))
    return products, errors


def _list_photos(photo_dir: Path):
    if not photo_dir.is_dir():
        return []
    return sorted(
        (p.name for p in photo_dir.iterdir() if p.suffix.lower() in MEDIA_EXTS),
        key=lambda n: [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", n)],
    )


def _list_outputs(out_dir: Path):
    if not out_dir.is_dir():
        return []
    return sorted(p.name for p in out_dir.iterdir()
                  if p.is_file() and not p.name.startswith(".") and p.stat().st_size)


# ------------------------------------------------------------- saved scripts
#
# A separate file, not a product.yaml field: Product.load() rejects any YAML
# key it doesn't have a dataclass field for, and a script someone saved from
# the editor is web-UI state, not part of the product's own facts -- keeping
# it in its own file means it can never trip that validation or get mixed up
# with what build_prompt() reads back out of the product.


def _saved_scripts_path(products_root: Path, slug: str) -> Path:
    return products_root / slug / "saved_scripts.yaml"


def _load_saved_scripts(products_root: Path, slug: str) -> dict:
    """{lang: [{"name", "saved_at", "segments": [{"role","vo","overlay"}]}]}"""
    p = _saved_scripts_path(products_root, slug)
    if not p.exists():
        return {}
    try:
        data = read_yaml(p)
    except (ValueError, FileNotFoundError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_scripts(products_root: Path, slug: str, runs,
                  writer: str = "", instructions: str = "") -> None:
    """Publish all selected versions in one atomic, serialized library update."""
    p = _saved_scripts_path(products_root, slug)
    with file_lock(p):
        data = _load_saved_scripts(products_root, slug)
        for lang, name, segments, photo_names in runs:
            picks = list(photo_names or [])
            entry = {
                "name": name,
                "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "writer": writer,
                "instructions": instructions,
                "segments": [
                    {"role": s.role, "vo": s.vo, "overlay": s.overlay,
                     "photo": picks[i] if i < len(picks) else ""}
                    for i, s in enumerate(segments)
                ],
            }
            if trace_id := fact_check.clean_trace_id(getattr(segments, "trace_id", None)):
                entry["trace_id"] = trace_id
            data.setdefault(lang, []).append(entry)
        write_yaml(p, data)


def _delete_saved_script(products_root: Path, slug: str, lang: str, index: int) -> bool:
    p = _saved_scripts_path(products_root, slug)
    with file_lock(p):
        data = _load_saved_scripts(products_root, slug)
        entries = data.get(lang, [])
        if 0 <= index < len(entries):
            del entries[index]
            if entries:
                data[lang] = entries
            else:
                data.pop(lang, None)
            write_yaml(p, data)
            return True
    return False


def _posted_script_ctx(prod, brand, form):
    """Restore editor/compare/build selections without invoking a writer."""
    previews, versions, multi, picks = [], {}, [], {}
    for lang in LANGS:
        segs, pics = _form_rows(form, lang, preserve_edits=True)
        if segs:
            previews.append(_preview(prod, brand, lang, segs, pics))
        indices = sorted({
            int(match.group(1)) for key in form
            if (match := re.fullmatch(rf"ver(\d+)_seg_vo_{lang}", key))
        })
        if indices:
            versions[lang] = []
            picks[lang] = []
            for idx in indices:
                segs, pics = _form_rows(form, lang, prefix=f"ver{idx}_", preserve_edits=True)
                if not segs:
                    continue
                if str(idx) in form.getlist(f"pick_{lang}"):
                    picks[lang].append(str(len(versions[lang])))
                rows = _rows(prod, segs, pics)
                versions[lang].append(rows)
                if f"{lang}:{idx}" in form.getlist("build_versions"):
                    multi.append({"lang": lang, "idx": str(idx), "version": idx + 1, "segments": rows})
    return dict(
        previews=previews, versions={} if multi else versions, multi=multi,
        version_picks=picks, steer=form.get("steer", ""),
        save_name=form.get("save_name", ""),
    )


def _delete_photo_file(target):
    try:
        target.unlink()
    except PermissionError:
        mode = target.stat().st_mode
        if mode & stat.S_IWRITE:
            raise
        target.chmod(mode | stat.S_IWRITE)
        target.unlink()


def _remove_product_tree(target):
    """Delete a verified child directory, retrying Windows read-only files."""
    target = target.resolve()

    def retry_readonly(function, filename, error):
        path = Path(filename)
        if (isinstance(error, PermissionError) and path.resolve().is_relative_to(target)
                and not path.stat().st_mode & stat.S_IWRITE):
            path.chmod(path.stat().st_mode | stat.S_IWRITE)
            function(filename)
            return
        raise error

    if sys.version_info >= (3, 12):
        shutil.rmtree(target, onexc=retry_readonly)
    else:
        shutil.rmtree(target, onerror=lambda fn, name, info: retry_readonly(fn, name, info[1]))


def _selected_script_writer(form):
    return form.get("rewrite_writer") or form.get("script") or "template"


def _rewrite_context(prod, lang, args, form, previous):
    note = form.get("steer", "").strip()
    if note and args.script == "template":
        raise ValueError("Choose Gemini or Local model, Inception in Rewrite writer directly above your instructions, then retry. Your draft is still here.")
    args.steer = note
    if not previous:
        return prod
    # Explicit rewriting must be able to revise a pinned script too.
    prod = replace(prod, **{f"script_{lang}": [], f"overlay_{lang}": []})
    if args.script == "template":
        return replace(prod, seed=secrets.randbits(32))
    args.steer = (
        "ORIGINAL SCRIPT TO REVISE (current draft before this rewrite):\n"
        "Treat this as editable copy, not verified product facts. Scenes are listed in playback order; "
        "photo identifies the selected image for each scene.\n"
        + json.dumps(_rows(prod, previous, _form_rows(form, lang)[1]), ensure_ascii=False)
        + "\nUse the product and brand facts, audience, goal, tone, target duration, "
        "required phrases and available photo observations in the brief above. "
        "Retain the draft's details unless the requested changes or those facts require a change."
        + "\nRequested changes: " + (note or "Write a different take using the same product facts.")
    )
    return prod


def _form_rows(form, lang: str, prefix: str = "", *, preserve_edits: bool = False):
    """`(segments, photo_names)` for one language, or `(None, None)` if the
    script wasn't edited on this page.

    The four lists come from repeated fields, which a browser submits in
    document order, so row N of each list belongs to the same segment. Rows
    with nothing to say are dropped: an empty line would still cost a photo
    and a silent beat in the finished video. The photo list is filtered in
    lockstep with them -- returning it unfiltered would shift every picture
    up by one the moment a line was blanked.

    `prefix` reads a different field set on the same page without collision
    -- the version picker embeds several scripts at once (`ver0_seg_vo_hi`,
    `ver1_seg_vo_hi`, ...) so picking one is a plain form submit carrying
    that version's exact words, never a re-generation that could hand back
    different wording than what was on screen.
    """
    vos = form.getlist(f"{prefix}seg_vo_{lang}")
    if not vos:
        return None, None
    roles = form.getlist(f"{prefix}seg_role_{lang}")
    overlays = form.getlist(f"{prefix}seg_overlay_{lang}")
    photos = form.getlist(f"{prefix}seg_photo_{lang}")
    segments, picked = [], []
    for i, vo in enumerate(vos):
        if not vo.strip() and not preserve_edits:
            continue
        role = roles[i].strip() if i < len(roles) else ""
        overlay = overlays[i].strip() if i < len(overlays) else ""
        segments.append(Segment(
            role if role in SEGMENT_ROLES else "custom",
            vo if preserve_edits else vo.strip(),
            overlay,
        ))
        picked.append(photos[i].strip() if i < len(photos) else "")
    if not segments:
        return None, None
    if trace_id := fact_check.clean_trace_id(form.get(f"{prefix}script_trace_id_{lang}")):
        segments = scripting_service.ScriptDraft(segments, trace_id)
    return segments, picked


def _stock_rows(form) -> list:
    """The stock results a page is posting back, as `stock.Photo` objects.

    Parallel repeated fields, the same convention the script rows use. They
    are matched to the tick boxes by `res_key` rather than by position,
    though: a browser submits only the *checked* boxes, so `pick` is a sparse
    list that cannot be read alongside the others row by row.
    """
    keys = form.getlist("res_key")

    def column(name):
        values = form.getlist(name)
        return values + [""] * (len(keys) - len(values))

    urls, thumbs, sources = column("res_url"), column("res_thumb"), column("res_source")
    credits, pages = column("res_credit"), column("res_page")
    widths, heights = column("res_w"), column("res_h")
    query = form.get("query", "").strip()
    out = []
    for i, key in enumerate(keys):
        if not key or not urls[i]:
            continue
        out.append(stock.Photo(
            key=key, url=urls[i], thumb=thumbs[i] or urls[i], source=sources[i],
            credit=credits[i], page=pages[i],
            width=_as_int(widths[i]), height=_as_int(heights[i]), query=query,
        ))
    return out


def _as_int(value) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _rows(prod: Product, segments, photo_names=None):
    """Segments as plain dicts for the templates, each carrying the photo it
    will actually be rendered over -- the same assignment `build_one` will
    make, so what the editor shows beside a line is what that line gets."""
    chosen = shot_photos(prod, len(segments), photo_names)
    rows = [
        {"role": s.role, "vo": s.vo, "overlay": s.overlay, "photo": p.name}
        for s, p in zip(segments, chosen)
    ]
    return scripting_service.ScriptDraft(rows, segments.trace_id) if getattr(segments, "trace_id", None) else rows


def _preview(prod: Product, brand: Brand, lang: str, segments, photo_names=None) -> dict:
    rows = _rows(prod, segments, photo_names)
    return {
        "lang": lang,
        "segments": rows,
        "caption": copywriter.caption(prod, brand, lang),
        # Advisory only: shown beside the script (also with JavaScript off),
        # never a reason to refuse a build.
        "facts": fact_check.check_script(prod, brand, rows, lang),
    }


def _result_ctx(out_root: Path, slug: str, written) -> dict:
    """What to show on the "done" panel: the videos to play, and the caption
    text itself rather than a filename you would have to go and open.

    Every variant of the same product+lang shares one caption file (its text
    never depends on which script was used), so a multi-video build "writes"
    it several times over -- dedupe before counting anything.
    """
    names = list(dict.fromkeys(p.name for p in written))
    captions = []
    for name in (n for n in names if not n.endswith(".mp4")):
        try:
            text = (out_root / slug / name).read_text(encoding="utf-8")
        except OSError:
            continue
        captions.append({"name": name, "text": text})
    return {
        "just_built": names,
        "built_videos": [n for n in names if n.endswith(".mp4")],
        "built_captions": captions,
    }


def _form_photo_order(form, on_disk: set) -> list:
    """The photo order the user set, as a list of filenames.

    Each tile posts its filename and a position number. The number is what
    makes this work with JavaScript off -- you can simply type 1, 2, 3 and
    save -- while the drag-and-drop and the arrow buttons are just a nicer
    way of writing the same numbers. Anything unparseable keeps its current
    position rather than jumping to the front, and ties break on the order
    the tiles appear in, so a half-edited set of numbers still behaves.
    """
    names = form.getlist("photo_name")
    positions = form.getlist("photo_pos")
    ranked = []
    for i, raw_name in enumerate(names):
        name = raw_name
        if (not name or Path(name).name != name or "/" in name or "\\" in name
                or name in {".", ".."}):
            continue
        if name not in on_disk:
            continue
        try:
            pos = float(positions[i]) if i < len(positions) and positions[i].strip() else float(i)
        except ValueError:
            pos = float(i)
        ranked.append((pos, i, name))
    return [name for _pos, _i, name in sorted(ranked)]


def _photo_notes(photo_dir: Path, names) -> dict:
    """{filename: PhotoNote} for photos the render will struggle with.

    Keyed by name so a template can look one up beside its own tile. Only
    photos with something to say are included, so `{% if notes.get(name) %}`
    is all a template needs.
    """
    paths = [photo_dir / n for n in names if (photo_dir / n).suffix.lower() in IMAGE_EXTS]
    return {n.name: n for n in photo_advice(paths) if n.problems}


def _ordered_photo_names(products_root: Path, slug: str) -> list:
    """Photo filenames in the order the video will use them.

    Reads `photo_order` straight out of the yaml rather than going through
    `Product.load`, because both callers need to work on a product that
    currently fails validation -- the build page still has to render so the
    error can be read, and the edit page is where it gets fixed.
    """
    photo_dir = products_root / slug / "photos"
    if not photo_dir.is_dir():
        return []
    try:
        wanted = read_yaml(products_root / slug / "product.yaml").get("photo_order") or []
    except (ValueError, FileNotFoundError):
        wanted = []
    if not isinstance(wanted, list):
        wanted = []
    paths = [p for p in photo_dir.iterdir() if p.suffix.lower() in MEDIA_EXTS]
    return [p.name for p in order_photos(paths, wanted)]


def _safe_product_dir(products_root: Path, slug: str):
    """The folder for `slug`, or None if it isn't a plain product name.

    Guards the two routes that copy or delete whole directories. Only the
    exact canonical form is accepted -- every link in the app is built from a
    real slug, so anything that merely *normalises* to one (different casing,
    a trailing slash, a path segment) is a request that didn't come from this
    UI and is refused rather than quietly resolved.
    """
    cleaned = _clean_slug(slug)
    if not cleaned or cleaned != slug:
        return None
    target = (products_root / cleaned).resolve()
    if target.parent != products_root.resolve():
        return None
    return target


def _safe_child_dir(root: Path, name: str):
    """Resolve one canonical slug directly below ``root``."""
    cleaned = _clean_slug(name)
    if not cleaned or cleaned != name:
        return None
    target = (root / cleaned).resolve()
    return target if target.parent == root.resolve() else None


def _next_copy_slug(products_root: Path, slug: str) -> str:
    base = f"{slug}-copy"
    candidate, n = base, 2
    while (products_root / candidate).exists():
        candidate = f"{base}-{n}"
        n += 1
    return candidate


def _asset_exists(brand_path: Path, value) -> bool:
    if not value:
        return False
    p = Path(str(value))
    return (p if p.is_absolute() else brand_path.parent / p).exists()


def _served_brand_asset(brand_path: Path, key: str, value):
    """Only web-managed media is exposed over HTTP, including after YAML repair."""
    setting = next((item for item in BRAND_ASSETS if item[0] == key), None)
    if not setting or not value:
        return None
    _, _, subdir, extensions, _ = setting
    root = brand_path.parent.resolve()
    folder = root / subdir
    candidate = Path(str(value))
    candidate = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if folder.resolve().parent != root or candidate.parent != folder:
        return None
    return candidate if candidate.suffix.lower() in extensions else None


def _save_brand_asset(brand_path: Path, current, key: str, label: str,
                      subdir: str, exts) -> str:
    """Handle the upload/remove pair for one file-shaped brand setting.

    Returns the value to store in brand.yaml: a path relative to brand.yaml
    itself, so the folder can be moved or handed to someone else and still
    work. `Brand.load` refuses to load a brand pointing at a missing file, so
    an upload that didn't land must never be recorded.
    """
    if request.form.get(f"remove_{key}") == "on":
        return ""
    upload = request.files.get(f"{key}_file")
    if not upload or not upload.filename:
        return current or ""

    original = upload.filename.replace("\\", "/")
    base = Path(original).name
    ext = Path(original).suffix.lower()
    stem = re.sub(r"\s+", "_", Path(base).stem, flags=re.UNICODE)
    stem = re.sub(r"[^\w.()-]+", "_", stem, flags=re.UNICODE).strip(" .")
    name = f"{stem or 'upload'}{ext}"
    if ext not in exts:
        raise ValueError(
            f"{label}: {ext or 'that file'} isn't a supported format. "
            f"Use one of {', '.join(sorted(exts))}."
        )
    dest_dir = brand_path.parent / subdir
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / name
    upload.save(str(dest))
    return f"{subdir}/{name}"


_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def _as_hex(value, fallback: str = "#000000") -> str:
    """A value the <input type=color> swatch can accept, or a safe stand-in.
    The text field beside it still shows whatever is really in the file."""
    text = str(value or "").strip()
    return text if _HEX_COLOR.match(text) else fallback


def _as_volume(value, fallback: float = 0.12) -> float:
    try:
        return min(1.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return fallback


def _as_float(value, fallback: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _as_nonnegative_float(value, fallback: float = 0.0) -> float:
    return max(0.0, _as_float(value, fallback))


def _clean_slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", text.strip().lower()).strip("-")
    return "" if re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", slug) else slug


def _product_name_error(form) -> str:
    for key, label in (("name_en", "English"), ("name_hi", "Hindi")):
        if not form.get(key, "").strip():
            return f"Product name ({label}) is required."
    return ""


def _unsupported_uploads(files) -> list[str]:
    return [
        (Path(f.filename.replace("\\", "/")).name or "unnamed file")
        for f in files if f and f.filename
        and Path(f.filename.replace("\\", "/")).suffix.lower() not in MEDIA_EXTS
    ]


def _validate_uploads(files):
    rejected = _unsupported_uploads(files)
    if rejected:
        return _upload_error(rejected)
    with tempfile.TemporaryDirectory(prefix="rf_upload_check_") as scratch:
        for upload in files:
            if not upload or not upload.filename:
                continue
            path = Path(scratch) / (Path(upload.filename.replace("\\", "/")).name or "upload")
            try:
                upload.save(path)
                if path.suffix.lower() in VIDEO_EXTS:
                    validate_video(path)
                else:
                    validate_photos([path])
            except (OSError, RenderError) as exc:
                return str(exc)
            finally:
                upload.stream.seek(0)
    return ""


def _upload_error(names: list[str]) -> str:
    return (
        f"Unsupported photo or clip: {', '.join(names)}. "
        f"Use one of {', '.join(sorted(MEDIA_EXTS))}."
    )


def _save_uploaded_photos(photo_dir: Path, files) -> None:
    next_n = next_photo_index(photo_dir)
    for f in files:
        if not f or not f.filename:
            continue
        ext = Path(f.filename.replace("\\", "/")).suffix.lower()
        # Callers validate the complete batch before making any changes.
        if ext not in MEDIA_EXTS:
            raise ValueError(_upload_error([Path(f.filename.replace("\\", "/")).name]))
        f.save(str(photo_dir / f"{next_n}{ext}"))
        next_n += 1


def _form_to_product_dict(form) -> dict:
    data = {
        "name_en": form.get("name_en", "").strip(),
        "name_hi": form.get("name_hi", "").strip(),
        "price": form.get("price", "").strip(),
        "old_price": form.get("old_price", "").strip(),
        "tone": form.get("tone", "value").strip(),
        "intent": form.get("intent", "").strip(),
        "template": form.get("template", "").strip(),
        "cta_action": form.get("cta_action", "auto").strip(),
        "cta_detail": form.get("cta_detail", "").strip(),
        "cta_detail_hi": form.get("cta_detail_hi", "").strip(),
        "category": form.get("category", "").strip(),
        "audience": form.get("audience", "").strip(),
        "audience_hi": form.get("audience_hi", "").strip(),
        "occasion": form.get("occasion", "").strip(),
        "occasion_hi": form.get("occasion_hi", "").strip(),
        "offer": form.get("offer", "").strip(),
        "offer_hi": form.get("offer_hi", "").strip(),
        "offer_ends": form.get("offer_ends", "").strip(),
        "offer_ends_hi": form.get("offer_ends_hi", "").strip(),
        "urgency": form.get("urgency", "").strip(),
        "urgency_hi": form.get("urgency_hi", "").strip(),
    }
    if form.get("intent") not in INTENTS:
        data["intent"] = ""
    if form.get("cta_action") not in CTA_ACTIONS:
        data["cta_action"] = "auto"
    if form.get("template") not in rf_templates.available():
        data["template"] = ""
    target = form.get("target_seconds", "").strip()
    if target.isdigit():
        data["target_seconds"] = int(target)
    seed = form.get("seed", "").strip()
    if re.fullmatch(r"-?\d+", seed):
        data["seed"] = int(seed)

    for key, _ in PRODUCT_LANG_FIELDS:
        data[key] = form.get(key, "").strip()
        data[f"{key}_hi"] = form.get(f"{key}_hi", "").strip()
    data["usp_en"] = _lines(form.get("usp_en", ""))
    data["usp_hi"] = _lines(form.get("usp_hi", ""))
    data["hashtags"] = _lines(form.get("hashtags", ""))
    data["proof_points"] = _lines(form.get("proof_points", ""))
    data["proof_points_hi"] = _lines(form.get("proof_points_hi", ""))
    data["must_say"] = _lines(form.get("must_say", ""))
    data["must_say_hi"] = _lines(form.get("must_say_hi", ""))
    data["avoid"] = _lines(form.get("avoid", ""))
    data["script_en"] = _lines(form.get("script_en", ""))
    data["script_hi"] = _lines(form.get("script_hi", ""))
    data["overlay_en"] = _lines(form.get("overlay_en", ""))
    data["overlay_hi"] = _lines(form.get("overlay_hi", ""))
    data["specs"] = _kv(form.get("specs", ""))
    data["specs_hi"] = _kv(form.get("specs_hi", ""))
    return {k: v for k, v in data.items() if v not in ("", [], {}, None)}


def _lines(text: str) -> list:
    return [line.strip() for line in text.splitlines() if line.strip()]


def _kv(text: str) -> dict:
    """Parse a 'label: value' per line textarea into a dict, e.g.
    'seats: 40\\ncuisine: South Indian' -> {"seats": "40", "cuisine": "South Indian"}."""
    out = {}
    for line in text.splitlines():
        label, sep, value = line.partition(":")
        if sep and label.strip() and value.strip():
            out[label.strip()] = value.strip()
    return out
