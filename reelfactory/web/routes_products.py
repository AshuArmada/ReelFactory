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
    @app.get("/products/new")
    def product_new():
        return render_template("product_edit.html", **ctx._product_form_ctx(
            is_new=True, slug="", data={}, photos=[]))

    @app.post("/products/new")
    def product_create():
        slug = h._clean_slug(request.form.get("slug", ""))
        if not slug:
            return render_template("product_edit.html", **ctx._product_form_ctx(
                is_new=True, slug=request.form.get("slug", ""), data=request.form, photos=[],
                error="Use a folder name with lowercase letters, numbers and dashes. Windows device names such as con, aux and nul are reserved.")), 400
        prod_dir = ctx.products_root / slug
        if prod_dir.exists():
            return render_template("product_edit.html", **ctx._product_form_ctx(
                is_new=True, slug=slug, data=request.form, photos=[],
                error=f"A product folder named '{slug}' already exists.")), 400
        uploads = request.files.getlist("photos")
        upload_error = h._product_name_error(request.form) or h._validate_uploads(uploads)
        if upload_error:
            return render_template("product_edit.html", **ctx._product_form_ctx(
                is_new=True, slug=slug, data=request.form, photos=[],
                error=upload_error)), 400
        (prod_dir / "photos").mkdir(parents=True)
        data = h._form_to_product_dict(request.form)
        write_yaml(prod_dir / "product.yaml", data)
        h._save_uploaded_photos(prod_dir / "photos", uploads)
        return redirect(url_for("product_edit", slug=slug))

    # ------------------------------------------------------- catalog import

    ctx.import_staging = ctx.brand_path.parent / ".import-staging"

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
            rows = importer.parse_catalog(text, importer.existing_slugs(ctx.products_root))
        except ValueError as exc:
            return _import_page(text, error=str(exc), status=400)
        # The confirm step re-reads these exact bytes, named by their hash, so
        # what gets created is what was previewed -- not a re-posted copy that
        # a form field limit or a browser could have altered on the way.
        token = h._stage_catalog(ctx.import_staging, text) if all(r.ok for r in rows) else ""
        return _import_page(text, rows, token)[0]

    @app.post("/products/import/create")
    def product_import_create():
        token = request.form.get("token", "")
        expected = request.form.getlist("expect_slug")
        text = h._staged_catalog(ctx.import_staging, token)
        if text is None:
            return _import_page(error="This preview has expired. Load the catalog again.", status=400)
        try:
            rows = importer.parse_catalog(text, importer.existing_slugs(ctx.products_root))
        except ValueError as exc:
            return _import_page(text, error=str(exc), status=400)
        if not all(r.ok for r in rows) or [r.slug for r in rows] != expected:
            return _import_page(text, rows, "", error="Something changed since the preview (a product with one of "
                                "these names may have been created). Review the rows below and load the catalog again.",
                                status=409)
        try:
            created = importer.write_products(rows, ctx.products_root)
        except (ValueError, OSError) as exc:
            return _import_page(text, rows, "", error=str(exc), status=409)
        (ctx.import_staging / f"{token}.csv").unlink(missing_ok=True)
        return redirect(url_for("index", notice=f"Created {len(created)} product{'s' if len(created) != 1 else ''}. "
                                "Add photos to each one before building a reel."))

    @app.get("/products/<slug>/edit")
    def product_edit(slug):
        prod_dir = ctx.products_root / slug
        spec = prod_dir / "product.yaml"
        if not spec.exists():
            return h._not_found_page(f"No product named '{slug}'.")
        try:
            data = read_yaml(spec)
        except ValueError as exc:
            return ctx._repair_page("product", spec, str(exc))
        photos = h._ordered_photo_names(ctx.products_root, slug)
        return render_template("product_edit.html", **ctx._product_form_ctx(
            is_new=False, slug=slug, data=data, photos=photos,
            notice=request.args.get("notice", ""),
            start_step={"photos": 1, "details": 2}.get(request.args.get("step"), 0),
            manage_open=request.args.get("manage") == "1",
            photo_notes=h._photo_notes(prod_dir / "photos", photos),
            photo_credits=stock.load_credits(prod_dir),
            **ctx._photo_analysis_ctx(prod_dir, photos),
        ))

    @app.post("/products/<slug>/repair")
    @ctx.product_transaction
    def product_repair(slug):
        prod_dir = h._safe_product_dir(ctx.products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return h._not_found_page(f"No product named '{slug}'.")
        spec = prod_dir / "product.yaml"
        source = request.form.get("source", "")
        data, error = ctx._repair_yaml("product", spec, source)
        if error:
            return ctx._repair_page("product", spec, error, 400, source)
        atomic_text(spec, source)
        return redirect(url_for("product_edit", slug=slug))

    @app.post("/products/<slug>/edit")
    @ctx.product_transaction
    def product_update(slug):
        prod_dir = ctx.products_root / slug
        spec = prod_dir / "product.yaml"
        if not spec.exists():
            return h._not_found_page(f"No product named '{slug}'.")
        raw = {
            k: v for k, v in read_yaml(spec).items()
            if k in Product.__dataclass_fields__ and k not in {"slug", "dir", "photos"}
        }
        uploads = request.files.getlist("photos")
        name_error = h._product_name_error(request.form)
        upload_error = name_error or h._validate_uploads(uploads)
        if upload_error:
            photos = h._ordered_photo_names(ctx.products_root, slug)
            return render_template("product_edit.html", **ctx._product_form_ctx(
                is_new=False, slug=slug, data=request.form, photos=photos,
                start_step=0 if name_error else 1,
                photo_notes=h._photo_notes(prod_dir / "photos", photos),
                photo_credits=stock.load_credits(prod_dir),
                **ctx._photo_analysis_ctx(prod_dir, photos), error=upload_error)), 400
        # Empty controls mean "remove this override". Drop every setting the
        # form owns before merging its non-empty representation.
        for key in h.PRODUCT_FORM_FIELDS:
            raw.pop(key, None)
        raw.update(h._form_to_product_dict(request.form))

        photo_dir = prod_dir / "photos"
        removed = []
        failed = []
        available = set(h._list_photos(photo_dir))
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
                h._app_attr("_delete_photo_file", h._delete_photo_file)(target)
                removed.append(name)
            except OSError as exc:
                record_failure(exc)
                failed.append(name)
        h._save_uploaded_photos(photo_dir, uploads)
        # A deleted photo's provenance record has nothing left to describe, and
        # the numbering reuses filenames -- a stale entry would eventually be
        # read as the credit for a different photo altogether.
        if removed:
            stock.forget_credits(prod_dir, removed)

        # Written after the deletes and the uploads, so the order reflects
        # what is actually on disk now. order_photos() tolerates both drift
        # directions anyway, but storing a list full of ghosts would make
        # product.yaml steadily less readable.
        order = h._form_photo_order(request.form, set(h._list_photos(photo_dir)))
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
        source = h._safe_product_dir(ctx.products_root, slug)
        if source is None or not (source / "product.yaml").exists():
            return h._not_found_page(f"No product named '{slug}'.")
        requested_slug = request.form.get("new_slug", "").strip()
        target_slug = h._clean_slug(requested_slug) if requested_slug else h._next_copy_slug(ctx.products_root, slug)
        target = h._safe_product_dir(ctx.products_root, target_slug)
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
        target = h._safe_product_dir(ctx.products_root, slug)
        if target is None or not target.is_dir():
            return h._not_found_page(f"No product named '{slug}'.")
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
            ctx.reviews.delete_product(slug)
            h._app_attr("_remove_product_tree", h._remove_product_tree)(target)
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
            out_dir = h._safe_child_dir(ctx.out_root, slug)
            if out_dir is None:
                note += " Its finished videos were kept because their folder is outside the output directory."
            elif out_dir.is_dir():
                try:
                    h._app_attr("_remove_product_tree", h._remove_product_tree)(out_dir)
                    note += " Its finished videos are gone too."
                except OSError as exc:
                    record_failure(exc)
                    note += " Some finished videos could not be deleted. Close any video player and remove them from the output folder."
        return redirect(url_for("index", notice=note))

    @app.get("/products/<slug>/photos/<path:filename>")
    def product_photo(slug, filename):
        prod_dir = h._safe_product_dir(ctx.products_root, slug)
        if prod_dir is None:
            return h._not_found_page("No such product.")
        return send_from_directory(prod_dir / "photos", filename)

    @app.post("/products/<slug>/scenes/media")
    @ctx.product_transaction
    def scene_media_upload(slug):
        """Add media without submitting or losing the scene editor's draft."""
        prod_dir = h._safe_product_dir(ctx.products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return {"error": "No such product."}, 404
        upload = request.files.get("media")
        if not upload or not upload.filename:
            return {"error": "Choose a picture or clip to upload."}, 400
        rejected = h._unsupported_uploads([upload])
        if rejected:
            return {"error": h._upload_error(rejected)}, 400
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
        prod_dir = h._safe_product_dir(ctx.products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return h._not_found_page(f"No product named '{slug}'.")
        try:
            prod = Product.load(prod_dir)
            brand = Brand.load(ctx.brand_path)
            result = photo_analysis.analyze(prod, brand)
            note = f"Saved {len(result['photos'])} photo descriptions and the overall product context. AI scripts will use both automatically."
        except (ValueError, FileNotFoundError, GeminiError) as exc:
            note = f"Photo analysis failed: {exc}"
        return redirect(url_for("product_edit", slug=slug, step="photos", notice=note))

    @app.post("/products/<slug>/photos/summary")
    def product_photo_summary_save(slug):
        prod_dir = h._safe_product_dir(ctx.products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return h._not_found_page(f"No product named '{slug}'.")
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
        prod_dir = h._safe_product_dir(ctx.products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return h._not_found_page(f"No product named '{slug}'.")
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
        prod_dir = h._safe_product_dir(ctx.products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return h._not_found_page(f"No product named '{slug}'.")
        try:
            index = int(request.form.get("summary_pick", ""))
            entry = photo_analysis.restore_snapshot(prod_dir, index)
            note = f"Restored photo summary '{entry.get('name', 'saved summary')}'."
        except (TypeError, ValueError):
            note = "That saved photo summary could not be found."
        return redirect(url_for("product_edit", slug=slug, step="photos", notice=note))

    @app.post("/products/<slug>/photos/summary/delete")
    def product_photo_summary_delete(slug):
        prod_dir = h._safe_product_dir(ctx.products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return h._not_found_page(f"No product named '{slug}'.")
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
            have_photos=len(h._ordered_photo_names(ctx.products_root, slug)),
        )

    @app.get("/products/<slug>/photos/stock")
    def stock_find(slug):
        if not (ctx.products_root / slug / "product.yaml").exists():
            return h._not_found_page(f"No product named '{slug}'.")
        return render_template("stock_photos.html", **_stock_ctx(slug))

    @app.post("/products/<slug>/photos/stock")
    def stock_search(slug):
        if not (ctx.products_root / slug / "product.yaml").exists():
            return h._not_found_page(f"No product named '{slug}'.")
        stock_ctx = _stock_ctx(slug, request.form)
        sharp = stock_ctx["sharp"]
        results, error = [], None
        try:
            # Over-fetch when the size filter is on, so ticking "big enough"
            # still fills the screen instead of returning three photos.
            results = stock.search(
                stock_ctx["query"], count=h.STOCK_COUNT * (3 if sharp else 1),
                sources=stock_ctx["chosen_sources"], orientation=stock_ctx["orientation"],
            )
            if sharp:
                results = stock.only_sharp(results)
            results = results[:h.STOCK_COUNT]
        except StockError as exc:
            record_failure(exc)
            error = str(exc)
        return render_template(
            "stock_photos.html", **stock_ctx, results=results,
            notes=stock.review(results), searched=not error, error=error,
        )

    @app.post("/products/<slug>/photos/stock/add")
    def stock_add(slug):
        prod_dir = h._safe_product_dir(ctx.products_root, slug)
        if prod_dir is None or not (prod_dir / "product.yaml").exists():
            return h._not_found_page(f"No product named '{slug}'.")

        # The chosen photos travel back as the hidden fields the results page
        # rendered, and only their URLs are fetched -- never a fresh search.
        # Re-running the query here could hand back a different set than the
        # one that was ticked, and stock APIs genuinely do reorder results.
        shown = h._app_attr("_stock_rows", h._stock_rows)(request.form)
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
                folder = h._safe_product_dir(ctx.products_root, slug)
                if folder is None:
                    raise ValueError("Invalid product selection.")
                product = Product.load(folder)
                if not product.photos:
                    raise ValueError(f"Add a photo to {product.name_en} before including it in a collection.")
                if product.collection_members or (folder / "collection.yaml").exists():
                    raise ValueError("Select individual products, rather than an existing collection.")
                selected.append(product)
            brand = Brand.load(ctx.brand_path)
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
        target = ctx.products_root / slug
        with tempfile.TemporaryDirectory(prefix="rf_collection_") as temporary:
            draft = Path(temporary)
            collections.create_draft(selected, name, draft, photo_picks=photo_picks)
            shutil.copytree(draft, target)
        return redirect(url_for("build_form", slug=slug))

