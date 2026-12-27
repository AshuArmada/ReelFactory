"""Local web UI for entering brand/product data, uploading photos, and
triggering builds -- an alternative to hand-editing yaml files.

Single-user, local-only tool: no auth, builds can run synchronously or through
the durable background render queue while the local server is running.
API settings can be edited in the browser; keys stay in local .env files.
"""
from __future__ import annotations

import os
import secrets
import types
from functools import wraps
from pathlib import Path

from flask import Flask, request

from ..domain import effects as rf_effects, templates as rf_templates
from ..domain.media_rules import ASPECTS
from ..domain.models import Brand, CTA_ACTIONS, IMAGE_EXTS, INTENTS, MEDIA_EXTS, Product, TONES, VIDEO_EXTS, write_yaml
from ..jobs import preflight
from ..pipeline import build as pipeline_build
from ..pipeline.build import PRESETS, TTS_CHOICES, shot_photos
from ..providers.tts import voice as rf_voice
from ..providers.vision import photo_analysis
from ..scripting import service as scripting_service
from ..scripting.service import SCRIPT_CHOICES
from ..storage import file_lock
from ..workflows import script_runs
from .diagnostics import configure_diagnostics
from .helpers import (  # noqa: F401
    BRAND_AI_FIELDS, BRAND_ASSETS, BRAND_COLOR_FIELDS, BRAND_DEFAULT_FIELDS,
    BRAND_ELEVENLABS_FIELDS, BRAND_FONT_FIELDS, BRAND_TEXT_FIELDS,
    BRAND_VOICE_FIELDS, EDGE_VOICES, LANGS, PRODUCT_FORM_FIELDS,
    PRODUCT_LANG_FIELDS, SEGMENT_ROLES, STOCK_COUNT, TTS_SAMPLE_CACHE_FILES,
    TTS_SAMPLE_MAX_CHARS, VARIANT_COUNT, VOICE_RATES,
    _as_float, _as_hex, _as_int, _as_nonnegative_float, _as_volume,
    _asset_exists, _clean_slug, _delete_photo_file, _delete_saved_script,
    _form_photo_order, _form_rows, _form_to_product_dict, _kv, _lines,
    _list_outputs, _list_photos, _list_products, _load_saved_scripts,
    _next_copy_slug, _not_found_page, _ordered_photo_names, _photo_notes,
    _posted_script_ctx, _product_name_error, _prune_samples,
    _remove_product_tree, _render_args, _result_ctx, _rewrite_context,
    _rows, _safe_child_dir, _safe_product_dir, _save_brand_asset,
    _save_scripts, _save_uploaded_photos, _saved_scripts_path,
    _selected_script_writer, _served_brand_asset, _stage_catalog,
    _staged_catalog, _stock_rows, _try_load_brand, _tts_sample,
    _unsupported_uploads, _upload_error, _validate_uploads, _preview,
)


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


    def run_metadata(slug, lang, prefix=""):
        key = request.form.get(f"{prefix}run_id_{lang}") or request.form.get("run_id")
        if key and script_runs.enabled() and reviews.valid_id(key, slug, lang):
            return {"run_id": key}
        return {}

    import_staging = brand_path.parent / ".import-staging"
    ctx = types.SimpleNamespace(
        brand_path=brand_path,
        products_root=products_root,
        out_root=out_root,
        reviews=reviews,
        import_staging=import_staging,
        product_transaction=product_transaction,
        run_metadata=run_metadata,
        brief_for_product=brief_for_product,
        research_instructions=research_instructions,
        _build_page_ctx=_build_page_ctx,
        _preview_ctx=_preview_ctx,
        _product_form_ctx=_product_form_ctx,
        _photo_analysis_ctx=_photo_analysis_ctx,
    )
    from . import routes_brand, routes_builds, routes_products, routes_scripts
    routes_brand.register(app, ctx)
    routes_products.register(app, ctx)
    routes_scripts.register(app, ctx)
    routes_builds.register(app, ctx)
    return app
