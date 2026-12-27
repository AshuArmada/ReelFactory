"""Focused route handlers registered by ``reelfactory.web.app.create_app``."""
from __future__ import annotations

import os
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


def register(app, ctx):
    run_metadata = ctx.run_metadata

    @app.post("/products/<slug>/queue")
    @ctx.product_transaction
    def build_queue(slug):
        try:
            prod = Product.load(ctx.products_root / slug)
            brand = Brand.load(ctx.brand_path)
        except (ValueError, OSError) as exc:
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form), error=str(exc)), 400
        try:
            args = h._render_args(request.form, brand, root=ctx.brand_path.parent)
            specs = request.form.getlist("build_versions")
            state = h._posted_script_ctx(prod, brand, request.form)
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
                    if lang not in h.LANGS or not idx.isdigit() or len(idx) > 2:
                        raise ValueError("Choose a valid script version.")
                    segments, photos = h._form_rows(request.form, lang, prefix=f"ver{idx}_")
                    runs.append(dict(lang=lang, segments=[asdict(s) for s in segments or []],
                                     photos=photos or [], variant_tag=f"_v{int(idx) + 1}",
                                     writer=args.script, trace_id=getattr(segments, "trace_id", None),
                                     **run_metadata(slug, lang, f"ver{idx}_")))
            else:
                for lang in dict.fromkeys(request.form.getlist("lang") or ["hi"]):
                    segments, photos = h._form_rows(request.form, lang)
                    runs.append(dict(lang=lang, segments=[asdict(s) for s in segments or []], photos=photos or [],
                                     writer=args.script, trace_id=getattr(segments, "trace_id", None),
                                     **run_metadata(slug, lang)))
            queue = app.extensions["render_queue"]
            queue.enqueue(prod, brand, args, request.form.getlist("aspect") or ["9:16"], runs)
            queue.start()
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form),
                                   **state, start_step=2, queued=True)
        except (ValueError, OSError) as exc:
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form),
                                   **h._posted_script_ctx(prod, brand, request.form),
                                   start_step=2, queue_error=str(exc)), 400

    @app.post("/products/<slug>/build")
    @ctx.product_transaction
    def build_run(slug):
        prod_dir = ctx.products_root / slug
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(ctx.brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form), error=str(exc)), 400

        aspects = request.form.getlist("aspect") or ["9:16"]
        try:
            if any(value not in ASPECTS for value in aspects):
                raise ValueError("Choose a valid output shape.")
            if any(value not in h.LANGS for value in request.form.getlist("lang")):
                raise ValueError("Choose a valid language.")
            args = h._render_args(request.form, brand, root=ctx.brand_path.parent)
        except ValueError as exc:
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form),
                                   **h._posted_script_ctx(prod, brand, request.form),
                                   start_step=2, error=str(exc)), 400

        # "lang:idx" markers left behind by picking more than one version of
        # some language on the compare screen -- one video per marker, using
        # that exact version's words, rather than the usual single script.
        multi_specs = request.form.getlist("build_versions")
        state = h._posted_script_ctx(prod, brand, request.form)
        if state["versions"] and not multi_specs:
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form), **state,
                                   start_step=1, error="Choose the versions to use before building."), 400
        if request.form.get("_reviewed_flow"):
            selected_langs = request.form.getlist("lang")
            if multi_specs:
                drafts = []
                version_langs = set()
                for spec in multi_specs:
                    lang, _, idx = spec.partition(":")
                    if lang not in h.LANGS or not idx.isdigit() or len(idx) > 2:
                        return render_template("build.html", **ctx._build_page_ctx(slug, request.form), **state,
                                               start_step=1, error="Choose a valid script version."), 400
                    version_langs.add(lang)
                    drafts.append(h._form_rows(request.form, lang, prefix=f"ver{idx}_")[0])
                complete = version_langs == set(selected_langs) and all(drafts)
            else:
                complete = bool(selected_langs) and all(h._form_rows(request.form, lang)[0] for lang in selected_langs)
            if not complete:
                return render_template("build.html", **ctx._build_page_ctx(slug, request.form), **state,
                                       start_step=1, error="Write and review a script for every selected language and version before building."), 400
        if multi_specs:
            written, error = [], None
            try:
                for spec in multi_specs:
                    lang, _, idx = spec.partition(":")
                    if lang not in h.LANGS or not idx.isdigit():
                        raise ValueError("That script version is invalid. Choose your versions again.")
                    segs, pics = h._form_rows(request.form, lang, prefix=f"ver{idx}_")
                    if not segs:
                        continue
                    args.run_id = run_metadata(slug, lang, f"ver{idx}_").get("run_id")
                    written += pipeline_build.build_one(
                        prod, brand, lang, aspects, ctx.out_root, args,
                        segments=segs, photo_names=pics, variant_tag=f"_v{int(idx) + 1}",
                    )
            except (TTSError, RenderError, ValueError, FileNotFoundError, GeminiError, LocalLLMError, HostedScriptError) as exc:
                record_failure(exc)
                error = str(exc)
            return render_template(
                "build.html", **ctx._build_page_ctx(slug, request.form), error=error,
                **state, build_warnings=args.warnings,
                # Every variant of the same product+lang shares one caption
                # file (its text never depends on which script was used), so
                # a multi-video build "writes" it several times over --
                # dedupe rather than list it once per video in "Done.".
                **h._result_ctx(ctx.out_root, slug, written),
            )

        langs = request.form.getlist("lang") or ["hi"]
        # A script edited on the page wins over the writer: render these exact
        # words. Anything not edited (a language never previewed) is written
        # fresh as before.
        edited = {lang: h._form_rows(request.form, lang) for lang in langs}
        if any(request.form.getlist(f"seg_vo_{lang}") and not segs
               for lang, (segs, _pics) in edited.items()):
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form), **state,
                                   start_step=1, error="Add at least one spoken line for each selected language."), 400

        written, error = [], None
        try:
            research_note = ctx.research_instructions(slug, request.form)
            if research_note and args.script == "template" and any(not segs for segs, _ in edited.values()):
                raise ValueError("Choose an AI writer to use this research brief, or uncheck Use this brief.")
            args.steer += research_note
            for lang in langs:
                segs, pics = edited.get(lang, (None, None))
                args.run_id = run_metadata(slug, lang).get("run_id")
                written += pipeline_build.build_one(
                    prod, brand, lang, aspects, ctx.out_root, args,
                    segments=segs, photo_names=pics,
                )
        except (TTSError, RenderError, ValueError, FileNotFoundError, GeminiError, LocalLLMError, HostedScriptError) as exc:
            record_failure(exc)
            error = str(exc)

        # Keep every draft, including unchecked languages and unfinished rows.
        # Rendering filters empty lines, but that must not discard editor state.
        return render_template(
            "build.html", **ctx._build_page_ctx(slug, request.form),
            **state, build_warnings=args.warnings,
            error=error, **h._result_ctx(ctx.out_root, slug, written),
        )

    @app.post("/products/<slug>/preview")
    def reel_preview(slug):
        """Render the current draft for playback without replacing final exports."""
        if not (ctx.products_root / slug / "product.yaml").exists():
            return {"error": "No such product."}, 404
        try:
            prod = Product.load(ctx.products_root / slug)
            brand = Brand.load(ctx.brand_path)
            lang = request.form.get("preview_lang", "")
            aspect = request.form.get("preview_aspect", "9:16")
            if lang not in h.LANGS or aspect not in ASPECTS:
                raise ValueError("Choose a valid preview language and shape.")
            words = request.form.getlist(f"seg_vo_{lang}")
            if not words or any(not line.strip() for line in words):
                raise ValueError("Write the script first. Fill in or remove empty scenes before previewing.")
            segments, pics = h._form_rows(request.form, lang)
            available = {p.name for p in prod.photos}
            if not pics or any(name not in available for name in pics):
                raise ValueError("Choose an available picture for every scene before previewing.")
            args = h._render_args(request.form, brand, root=ctx.brand_path.parent)
            if args.tts not in TTS_CHOICES:
                raise ValueError("Choose a valid voice provider before previewing.")
            args.preview = True
            args.preview_results = []
            args.preset, args.crf = "ultrafast", 26
            with PreviewCache(ctx.out_root / slug).job() as preview_root:
                pipeline_build.build_one(prod, brand, lang, [aspect], preview_root, args,
                          segments=segments, photo_names=pics)
                if not args.preview_results:
                    raise RenderError("The preview did not produce a video. Please try again.")
                result = args.preview_results[0]
                filename = result["path"].relative_to(ctx.out_root.resolve() / slug).as_posix()
            return {"url": url_for("output_file", slug=slug, filename=filename),
                    "scenes": result["scenes"], "lang": lang, "aspect": aspect}
        except (TTSError, RenderError, ValueError, OSError, GeminiError, LocalLLMError, HostedScriptError) as exc:
            record_failure(exc)
            return {"error": str(exc)}, 400

    @app.post("/products/<slug>/preview/clear")
    def preview_clear(slug):
        return PreviewCache(ctx.out_root / slug).clear()


    @app.get("/out/<slug>/<path:filename>")
    def output_file(slug, filename):
        out_dir = h._safe_child_dir(ctx.out_root, slug)
        if out_dir is None:
            return "No such output folder.", 404
        return send_from_directory(out_dir, filename)

    @app.post("/outputs/reveal")
    def outputs_reveal():
        payload = request.get_json(silent=True) or {}
        slug, filename = payload.get("slug", ""), payload.get("filename")
        folder = h._safe_child_dir(ctx.out_root, slug) if isinstance(slug, str) else None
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
                or not all(x in h.LANGS for x in langs) or writer not in SCRIPT_CHOICES):
            return {"ok": False, "queued": [], "errors": [{"error": "Choose valid products, writer, and languages."}]}, 400
        queued, errors = [], []
        brand = Brand.load(ctx.brand_path)
        args = RenderOptions(
            root=ctx.brand_path.parent, tts=brand.default_tts, voice_rate="", voice_delivery=brand.voice_delivery,
            preset="medium", no_music=False, script=writer, steer="",
            template=data.get("template") or None,
            visual_effects="none", effect_strength=.7, keep_temp=False,
        )
        queue = app.extensions["render_queue"]
        for slug in dict.fromkeys(slugs):
            prod_dir = h._safe_product_dir(ctx.products_root, slug) if isinstance(slug, str) else None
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


    @app.post("/products/<slug>/build/delete")
    def output_delete(slug):
        out_dir = h._safe_child_dir(ctx.out_root, slug)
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
            state = h._posted_script_ctx(Product.load(ctx.products_root / slug), Brand.load(ctx.brand_path), request.form)
        except (ValueError, OSError):
            pass
        return render_template(
            "build.html", **ctx._build_page_ctx(slug, request.form), **state,
            just_deleted=deleted, delete_failed=failed,
        )

