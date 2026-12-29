"""Focused route handlers registered by ``reelfactory.web.app.create_app``."""
from __future__ import annotations

import hashlib
import re
import shutil
import tempfile
import zlib
from dataclasses import replace
from functools import partial
from pathlib import Path

from flask import redirect, render_template, request, send_from_directory, url_for

from ..domain import fact_check
from ..domain.models import Brand, Product
from ..domain import product_sets as collections
from ..pipeline.build import TTS_CHOICES
from ..pipeline.options import WriterOptions
from ..providers.llm.gemini import GeminiError
from ..providers.llm.inception import HostedScriptError
from ..providers.llm.local import LocalLLMError
from ..providers.tts import voice as rf_voice
from ..providers.tts.voice import TTSError
from ..scripting import service as scripting_service, template_writer as copywriter
from ..scripting.service import SCRIPT_CHOICES
from ..scripting.template_writer import Segment
from ..storage import file_lock
from ..workflows import script_runs
from . import helpers as h
from .diagnostics import record_failure


def register(app, ctx):
    @app.get("/products/<slug>/build")
    def build_form(slug):
        prod_dir = ctx.products_root / slug
        if not (prod_dir / "product.yaml").exists():
            return h._not_found_page(f"No product named '{slug}'.")
        if (prod_dir / "collection.yaml").exists():
            try:
                prod = Product.load(prod_dir)
                brand = Brand.load(ctx.brand_path)
                previews = [h._preview(prod, brand, lang, copywriter.build(prod, brand, lang)) for lang in h.LANGS]
            except (ValueError, FileNotFoundError) as exc:
                return render_template("build.html", **ctx._build_page_ctx(slug), error=str(exc)), 400
            return render_template("build.html", **ctx._build_page_ctx(slug), **ctx._preview_ctx(previews))
        return render_template("build.html", **ctx._build_page_ctx(slug))


    def start_review(prod, brand, args, langs, research_note, *, variants=False):
        if h._safe_product_dir(ctx.products_root, prod.slug) != prod.dir or args.script not in SCRIPT_CHOICES:
            raise ValueError("Choose a valid product and script writer.")
        drafts = []
        fields = ("aspect", "steer", "tts", "voice_rate", "voice_delivery", "preset", "template",
                  "visual_effects", "effect_strength", "no_music", "whatsapp_safe", "research_brief_id", "use_research")
        settings = {k: request.form.getlist(k) for k in fields if k in request.form}
        settings["script"] = [args.script]
        for lang in dict.fromkeys(langs):
            if lang not in h.LANGS:
                raise ValueError("Choose a valid language.")
            previous, pics = h._form_rows(request.form, lang)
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
            source = h._rewrite_context(prod, lang, options, request.form, previous)
            options.steer += research_note
            count = h.VARIANT_COUNT if variants and not source.script_override(lang) else 1
            for idx in range(count):
                if variants and args.script == "template":
                    source = replace(source, seed=zlib.crc32(f"{prod.slug}-variant-{idx}".encode()))
                drafts.append((lang, idx, pics, partial(scripting_service.build_segments, source, brand, lang, options)))
        key = ctx.reviews.start(prod, brand, args.script, settings, drafts)
        return redirect(url_for("script_run", key=key), code=303)

    @app.get("/script-runs/<key>")
    def script_run(key):
        group = ctx.reviews.group(key) if script_runs.enabled() else []
        if not group:
            return h._not_found_page("This script review has expired or is unavailable.")
        slug = group[0]["slug"]
        folder = h._safe_product_dir(ctx.products_root, slug)
        if not folder or not folder.is_dir():
            return h._not_found_page("This product is no longer available.")
        prod = Product.load(folder)
        running = any(row["status"] == "running" for row in group)
        choices = {}
        for row in group:
            if row.get("segments"):
                row["lines"] = h._rows(prod, [Segment(**s) for s in row["segments"]], row["photos"])
                if row["status"] == "needs_review":
                    choices.setdefault(row["lang"], row["variant"])
        headers = {"Cache-Control": "no-store"}
        if running:
            headers["Refresh"] = "2"
        restore = [lang for lang in h.LANGS if group[0]["settings"].get(f"seg_vo_{lang}")]
        return render_template("script_run.html", slug=slug, runs=group, running=running, restore=restore,
                               choices=choices, settings=group[0]["settings"], batch=group[0]["batch"]), 200, headers

    @app.post("/products/<slug>/script")
    def script_preview(slug):
        prod_dir = ctx.products_root / slug
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(ctx.brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form), error=str(exc)), 400

        langs = request.form.getlist("lang") or ["hi"]
        args = WriterOptions(
            root=ctx.brand_path.parent, script=h._selected_script_writer(request.form),
            steer=request.form.get("steer", ""),
        )

        previews, error = [], None
        try:
            research_note = ctx.research_instructions(slug, request.form)
            if research_note and args.script == "template":
                raise ValueError("Choose an AI writer to use this research brief, or uncheck Use this brief.")
            if script_runs.enabled():
                return start_review(prod, brand, args, langs, research_note, variants=False)
            for lang in langs:
                previous, kept = h._form_rows(request.form, lang)
                target_lang = request.form.get("rewrite_lang", "")
                if previous and (request.form.get("write_missing") or (target_lang and target_lang != lang)):
                    previews.append(h._preview(prod, brand, lang, previous, kept))
                    continue
                rewrite_prod = h._rewrite_context(prod, lang, args, request.form, previous)
                args.steer += research_note
                segments = scripting_service.build_segments(rewrite_prod, brand, lang, args)
                # A fresh draft has no photo choices of its own, but the ones
                # already on screen were deliberate -- carry them across by
                # position so asking for new words doesn't silently reshuffle
                # the pictures too.
                _prev, kept = h._form_rows(request.form, lang)
                previews.append(h._preview(prod, brand, lang, segments,
                    collections.scene_photos(prod, kept) if prod.collection_members else kept))
        except (ValueError, GeminiError, LocalLLMError, HostedScriptError) as exc:
            record_failure(exc)
            error = str(exc)
            # Keep the posted draft, including unfinished scenes. If this was
            # first-time generation, retain languages that already succeeded.
            completed = {preview["lang"]: preview for preview in previews}
            previews = []
            for lang in langs:
                segs, pics = h._form_rows(request.form, lang, preserve_edits=True)
                if segs:
                    previews.append(h._preview(prod, brand, lang, segs, pics))
                elif lang in completed:
                    previews.append(completed[lang])

        return render_template(
            "build.html", **ctx._build_page_ctx(slug, request.form),
            **ctx._preview_ctx(previews, request.form), error=error,
        )

    @app.post("/products/<slug>/script/variants")
    def script_variants(slug):
        prod_dir = ctx.products_root / slug
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(ctx.brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form), error=str(exc)), 400

        langs = request.form.getlist("lang") or ["hi"]
        args = WriterOptions(
            root=ctx.brand_path.parent, script=h._selected_script_writer(request.form),
            steer=request.form.get("steer", ""),
        )

        versions, error = {}, None
        try:
            research_note = ctx.research_instructions(slug, request.form)
            if research_note and args.script == "template":
                raise ValueError("Choose an AI writer to use this research brief, or uncheck Use this brief.")
            if script_runs.enabled():
                return start_review(prod, brand, args, langs, research_note, variants=True)
            for lang in langs:
                previous, pics = h._form_rows(request.form, lang)
                rewrite_prod = h._rewrite_context(prod, lang, args, request.form, previous)
                args.steer += research_note
                drafts = scripting_service.build_segment_variants(rewrite_prod, brand, lang, args, n=h.VARIANT_COUNT)
                versions[lang] = [h._rows(prod, segs,
                    collections.scene_photos(prod, pics) if prod.collection_members else pics) for segs in drafts]
        except (ValueError, GeminiError, LocalLLMError, HostedScriptError) as exc:
            record_failure(exc)
            error = str(exc)

        return render_template(
            "build.html", **ctx._build_page_ctx(slug, request.form),
            **ctx._preview_ctx([
                h._preview(prod, brand, lang, segs, pics)
                for lang in langs
                for segs, pics in [h._form_rows(request.form, lang, preserve_edits=True)] if segs
            ] if error else [], request.form), versions={} if error else versions, error=error,
        )

    @app.post("/products/<slug>/script/pick")
    def script_pick(slug):
        prod_dir = ctx.products_root / slug
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(ctx.brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form), error=str(exc)), 400

        # pick_<lang> is now a checkbox group, so more than one version of the
        # same language can come back -- collect everything picked before
        # deciding which of the two very different outcomes this leads to.
        langs = request.form.getlist("lang") or ["hi"]
        picks: dict[str, list] = {}
        for lang in langs:
            for idx in request.form.getlist(f"pick_{lang}"):
                if not idx.isdigit():
                    continue
                segs, pics = h._form_rows(request.form, lang, prefix=f"ver{idx}_")
                if segs:
                    picks.setdefault(lang, []).append((idx, segs, pics))

        if not picks or any(lang not in picks for lang in langs):
            return render_template(
                "build.html", **ctx._build_page_ctx(slug, request.form),
                **h._posted_script_ctx(prod, brand, request.form), start_step=1,
                review_batch=request.form.get("review_batch"),
                error="Choose at least one version for each selected language.",
            ), 400

        review = {}
        multiple = any(len(entries) > 1 for entries in picks.values())
        if not request.form.get("review_batch"):
            review["run_fields"] = {
                (f"ver{idx}_" if multiple else "") + f"run_id_{lang}": linked
                for lang, entries in picks.items() for idx, _, _ in entries
                if (linked := ctx.run_metadata(slug, lang, f"ver{idx}_").get("run_id"))
            }
        elif script_runs.enabled():
            selected = {(lang, idx): (segs, pics) for lang, entries in picks.items() for idx, segs, pics in entries}
            try:
                states = ctx.reviews.approve(request.form["review_batch"], prod, brand, selected)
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
                 "segments": h._rows(prod, segs, pics)}
                for lang, entries in picks.items() for idx, segs, pics in entries
            ]
            return render_template(
                "build.html", **ctx._build_page_ctx(slug, request.form),
                **ctx._preview_ctx([], request.form), multi=multi, **review,
            )

        # The common case -- exactly one version per language -- keeps
        # today's behaviour: it becomes the single editable working script.
        previews = [
            h._preview(prod, brand, lang, segs, pics)
            for lang, entries in picks.items() for _idx, segs, pics in entries
        ]
        return render_template(
            "build.html", **ctx._build_page_ctx(slug, request.form),
            **ctx._preview_ctx(previews, request.form), **review,
        )

    @app.post("/products/<slug>/script/compare")
    def script_compare(slug):
        """Return selected versions to the picker, retaining edits and media."""
        try:
            prod = Product.load(ctx.products_root / slug)
            brand = Brand.load(ctx.brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form), error=str(exc)), 400
        restored = request.form.copy()
        specs = restored.poplist("build_versions")
        for lang in h.LANGS:
            restored.setlist(f"pick_{lang}", [spec.partition(":")[2] for spec in specs if spec.partition(":")[0] == lang])
        return render_template("build.html", **ctx._build_page_ctx(slug, restored),
                               **h._posted_script_ctx(prod, brand, restored), start_step=1)

    @app.post("/products/<slug>/script/save")
    def script_save(slug):
        prod_dir = ctx.products_root / slug
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(ctx.brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form), error=str(exc)), 400

        langs = request.form.getlist("lang") or ["hi"]
        edited = {lang: h._form_rows(request.form, lang) for lang in langs}
        name = request.form.get("save_name", "").strip()

        specs = request.form.getlist("build_versions")
        if specs:
            runs, error = [], None
            for spec in dict.fromkeys(specs):
                lang, _, idx = spec.partition(":")
                if lang not in h.LANGS or not idx.isdigit() or len(idx) > 2:
                    error = "Choose a valid script version."
                    break
                segs, pics = h._form_rows(request.form, lang, prefix=f"ver{idx}_")
                if not segs:
                    error = "Add at least one spoken line to every selected version before saving."
                    break
                runs.append((lang, idx, segs, pics))
            if not name:
                error = "Give the scripts a name before saving."
            if not error:
                try:
                    h._save_scripts(ctx.products_root, slug,
                                  [(lang, f"{name} / Version {int(idx) + 1}", segs, pics) for lang, idx, segs, pics in runs],
                                  writer=h._selected_script_writer(request.form),
                                  instructions=request.form.get("steer", "").strip())
                except OSError as exc:
                    record_failure(exc)
                    error = "Could not save the scripts. Your draft is still here. Check folder permissions or free disk space, then try again."
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form),
                                   **h._posted_script_ctx(prod, brand, request.form), start_step=1,
                                   save_error=error, script_saved=name if not error else None)

        error = None
        if not name:
            error = "Give the script a name before saving."
        elif not any(segs for segs, _ in edited.values()):
            error = "There is nothing to save yet."
        else:
            try:
                h._save_scripts(ctx.products_root, slug,
                              [(lang, name, segs, pics) for lang, (segs, pics) in edited.items() if segs],
                              writer=h._selected_script_writer(request.form),
                              instructions=request.form.get("steer", "").strip())
            except OSError as exc:
                record_failure(exc)
                error = "Could not save the script. Your draft is still here. Check folder permissions or free disk space, then try again."

        previews = [
            h._preview(prod, brand, lang, segs, pics)
            for lang, (segs, pics) in edited.items() if segs
        ]
        return render_template(
            "build.html", **ctx._build_page_ctx(slug, request.form),
            **(h._posted_script_ctx(prod, brand, request.form) if error else ctx._preview_ctx(previews, request.form)),
            start_step=1,
            error=(None if previews else error),
            save_error=(error if previews else None),
            script_saved=(name if not error else None),
        )

    @app.post("/products/<slug>/script/load")
    def script_load(slug):
        prod_dir = ctx.products_root / slug
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(ctx.brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form), error=str(exc)), 400

        # "lang:index" -- same shape as build_versions/pick_<lang>, so one
        # button carries both pieces the route needs.
        lang, _, idx_text = request.form.get("load_pick", "").partition(":")
        saved = h._app_attr("_load_saved_scripts", h._load_saved_scripts)(ctx.products_root, slug).get(lang, [])
        try:
            if lang not in h.LANGS or not idx_text.isdigit():
                raise ValueError("Invalid saved script selection")
            entry = saved[int(idx_text)]
        except (ValueError, IndexError):
            return render_template(
                "build.html", **ctx._build_page_ctx(slug, request.form),
                **h._posted_script_ctx(prod, brand, request.form), start_step=1,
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
        previews = [h._preview(prod, brand, lang, segs, pics)]
        restored = request.form.copy()
        restored.setlist("lang", [lang])
        restored["script"] = entry.get("writer") or "template"
        restored.pop("rewrite_writer", None)
        restored["steer"] = entry.get("instructions", "")
        return render_template(
            "build.html", **ctx._build_page_ctx(slug, restored),
            **ctx._preview_ctx(previews, restored), start_step=1,
        )

    @app.post("/products/<slug>/script/clear")
    def script_clear(slug):
        prod_dir = h._safe_product_dir(ctx.products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return h._not_found_page("No such product.")
        return render_template(
            "build.html", **ctx._build_page_ctx(slug, request.form),
            previews=[], steer="", start_step=1, script_cleared=True,
        )

    @app.post("/products/<slug>/script/saved/clear", endpoint="script_saved_clear")
    @app.post("/products/<slug>/script/saved/delete")
    def script_saved_delete(slug):
        prod_dir = h._safe_product_dir(ctx.products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return h._not_found_page("No such product.")
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(ctx.brand_path)
        except (FileNotFoundError, ValueError) as exc:
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form),
                                   start_step=1, error=str(exc)), 400

        # Deleting a library entry must not discard the separate working draft.
        state = h._posted_script_ctx(prod, brand, request.form)
        clear_all = request.endpoint == "script_saved_clear"
        error = None
        deleted = False
        try:
            if clear_all:
                saved_path = h._saved_scripts_path(ctx.products_root, slug)
                with file_lock(saved_path):
                    if saved_path.exists():
                        h._write_yaml(saved_path, {})
                deleted = True
            else:
                lang, _, idx_text = request.form.get("delete_pick", "").partition(":")
                deleted = lang in h.LANGS and idx_text.isdigit() and h._delete_saved_script(
                    ctx.products_root, slug, lang, int(idx_text))
                if not deleted:
                    error = "That saved script could not be found — it may already have been deleted."
        except OSError as exc:
            record_failure(exc)
            error = "Could not update the saved scripts. Check the error log and try again."
        return render_template(
            "build.html", **ctx._build_page_ctx(slug, request.form), **state,
            start_step=1, saved_scripts_open=True, script_deleted=bool(deleted) and not clear_all,
            scripts_cleared=bool(deleted) and clear_all, saved_error=error,
        )


    @app.post("/products/<slug>/script/hooks")
    def script_hooks(slug):
        data = request.get_json(silent=True) or {}
        lang, count = data.get("lang", "hi"), data.get("count", 3)
        if lang not in h.LANGS or type(count) is not int or not 1 <= count <= 5:
            return {"ok": False, "error": "Choose a valid language and hook count."}, 400
        try:
            existing = data.get("segments", [])
            if not isinstance(existing, list) or len(existing) > 20:
                return {"ok": False, "error": "Choose valid body scenes."}, 400
            body = "\n".join(str(item.get("voice", ""))[:1000] for item in existing if isinstance(item, dict))[:4000]
            prod, brand = Product.load(ctx.products_root / slug), Brand.load(ctx.brand_path)
            args = WriterOptions(
                root=ctx.brand_path.parent, script=data.get("writer", "template"),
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

    @app.post("/products/<slug>/script/rewrite-line")
    def script_rewrite_line(slug):
        """Rewrite one scene and leave every other posted field alone.

        JSON (build-rail.js) gets just the new line back. A plain form submit
        re-renders the editor from the posted form with that one row replaced.
        Nothing is written to disk either way."""
        folder = h._safe_product_dir(ctx.products_root, slug)
        if folder is None or not (folder / "product.yaml").is_file():
            if request.is_json:
                return {"ok": False, "error": "No such product."}, 404
            return h._not_found_page("No such product.")

        def rewrite(prod, brand, lang, segments, index, writer, note):
            if len(note) > h.LINE_NOTE_MAX_CHARS:
                raise ValueError(f"Keep the note under {h.LINE_NOTE_MAX_CHARS} characters.")
            return scripting_service.rewrite_scene(
                prod, brand, lang, segments, index,
                WriterOptions(root=ctx.brand_path.parent, script=writer), steer=note)

        failures = (OSError, ValueError, GeminiError, LocalLLMError, HostedScriptError)
        if request.is_json:
            data = request.get_json(silent=True)
            try:
                if not isinstance(data, dict):
                    raise ValueError("Send the line to rewrite as JSON.")
                note = data.get("steer") or ""
                if not isinstance(note, str):
                    raise ValueError("Write the note as text.")
                index = data.get("scene_index")
                done = rewrite(Product.load(folder), Brand.load(ctx.brand_path), data.get("lang"),
                               h._json_segments(data.get("segments")), index,
                               data.get("writer") or "template", note)
            except failures as exc:
                record_failure(exc)
                return {"ok": False, "error": str(exc)}, 400
            return {"ok": True, "index": index, "role": done.segment.role, "voice": done.segment.vo,
                    "on_screen": done.segment.overlay, "fact_check": done.fact_check}

        try:
            prod, brand = Product.load(folder), Brand.load(ctx.brand_path)
        except (OSError, ValueError) as exc:
            return render_template("build.html", **ctx._build_page_ctx(slug, request.form), error=str(exc)), 400
        restored, result, page_error = request.form.copy(), None, None
        try:
            prefix, lang, index = h._rewrite_line_target(request.form.get("rewrite_scene", ""))
            segments, _photos = h._form_rows(request.form, lang, prefix=prefix, preserve_edits=True)
            if not segments or index >= len(segments):
                raise ValueError("That line is no longer in the script. Choose a line to rewrite.")
        except ValueError as exc:
            page_error = str(exc)
        else:
            key = prefix + lang
            notes = request.form.getlist(f"rewrite_note_{key}")
            result = {"key": key, "index": index}
            try:
                done = rewrite(prod, brand, lang, segments, index, h._selected_script_writer(request.form),
                               notes[index].strip() if index < len(notes) else "")
            except failures as exc:
                record_failure(exc)
                result["error"] = str(exc)
            else:
                for field, value in (("seg_vo", done.segment.vo), ("seg_overlay", done.segment.overlay),
                                     ("rewrite_note", "")):
                    name = f"{field}_{key}" if field == "rewrite_note" else f"{prefix}{field}_{lang}"
                    values = restored.getlist(name)
                    values += [""] * (index + 1 - len(values))
                    values[index] = value
                    restored.setlist(name, values)
        failed = page_error or result.get("error")
        return render_template(
            "build.html", **ctx._build_page_ctx(slug, restored), **h._posted_script_ctx(prod, brand, restored),
            start_step=1, error=page_error, line_result=result, line_form=restored,
        ), 400 if failed else 200

    @app.post("/brand/voice-sample")
    def voice_sample():
        data = request.get_json(silent=True) or {}
        lang = data.get("lang", "hi")
        if lang not in h.LANGS:
            return {"ok": False, "error": "Choose hi or en."}, 400
        try:
            brand = Brand.load(ctx.brand_path)
            cache = ctx.brand_path.parent / ".voice-preview-cache"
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
        return send_from_directory(ctx.brand_path.parent / ".voice-preview-cache", filename)


    # ------------------------------------------------------ voice audition

    @app.post("/products/<slug>/tts-sample")
    def tts_sample(slug):
        """Speak one script line with the chosen voice settings, before a build.

        Cached by everything that changes the audio, so pressing Listen again
        (or on an unchanged line) never bills a cloud voice twice."""
        if h._safe_product_dir(ctx.products_root, slug) is None or not (ctx.products_root / slug / "product.yaml").is_file():
            return {"ok": False, "error": "No such product."}, 404
        data = request.get_json(silent=True) if request.is_json else None
        data = data if isinstance(data, dict) else request.form
        text = str(data.get("text") or "").strip()
        lang = str(data.get("lang") or "")
        backend = str(data.get("tts") or "")
        rate = str(data.get("voice_rate") or "")
        delivery = str(data.get("voice_delivery") or "").strip()
        if not 1 <= len(text) <= h.TTS_SAMPLE_MAX_CHARS:
            return {"ok": False, "error": f"Write a line of 1 to {h.TTS_SAMPLE_MAX_CHARS} characters to listen to."}, 400
        if lang not in h.LANGS:
            return {"ok": False, "error": "Choose a valid language."}, 400
        if backend not in TTS_CHOICES:
            return {"ok": False, "error": "Choose a valid voice."}, 400
        if rate not in h.VOICE_RATES:
            return {"ok": False, "error": "Choose a valid speaking pace."}, 400
        if len(delivery) > 1500:
            return {"ok": False, "error": "Keep voice delivery instructions under 1500 characters."}, 400
        try:
            brand = Brand.load(ctx.brand_path)
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}, 400
        try:
            path = h._tts_sample(brand, ctx.brand_path.parent / ".tts-sample-cache", text, lang, backend,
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
        if h._safe_product_dir(ctx.products_root, slug) is None:
            return {"error": "No such product."}, 404
        lang = request.form.get("lang", "")
        if lang not in h.LANGS:
            return {"error": "Choose a valid language."}, 400
        try:
            prod = Product.load(ctx.products_root / slug)
            brand = Brand.load(ctx.brand_path)
        except FileNotFoundError:
            return {"error": "No such product."}, 404
        except (ValueError, OSError) as exc:
            return {"error": str(exc)}, 400
        segments, _photos = h._form_rows(request.form, lang, preserve_edits=True)
        return fact_check.check_script(prod, brand, segments or [], lang)

    # ------------------------------------------- reopen a queued render's inputs

    def open_build_editor(slug, form, **extra):
        """Render the build editor from posted-style fields without saving
        anything: used to reopen a render job's exact recipe. product.yaml is
        only read."""
        prod = Product.load(ctx.products_root / slug)
        brand = Brand.load(ctx.brand_path)
        return render_template("build.html", **ctx._build_page_ctx(slug, form),
                               **h._posted_script_ctx(prod, brand, form), start_step=1, **extra)

    app.extensions["open_build_editor"] = open_build_editor


    ctx.start_review = start_review
