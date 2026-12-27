"""Render history and portable presets for the local editor."""
import json
import re

from flask import Blueprint, current_app, redirect, render_template, request, Response, url_for
from werkzeug.datastructures import MultiDict

from ..domain import effects, fact_check, looks as templates
from ..pipeline.build import PRESETS, TTS_CHOICES
from ..domain.media_rules import ASPECTS
from ..jobs.render_jobs import OPTIONAL_SETTINGS, RenderQueue, SETTINGS
from ..scripting.template_writer import LANGS

bp = Blueprint("render_jobs", __name__, url_prefix="/renders")


def queue():
    return current_app.extensions["render_queue"]


def register(app, workspace, out_root):
    app.extensions["render_queue"] = RenderQueue(workspace, out_root, app.extensions["error_logger"])
    app.register_blueprint(bp)


@bp.get("")
def page():
    return render_template("render_jobs.html", jobs=queue().jobs(), error=None)


@bp.get("/status")
def status():
    return {"jobs": queue().jobs()}


@bp.post("/start")
def start():
    queue().start()
    return redirect(url_for("render_jobs.page"))


@bp.post("/<id>/<action>")
def action(id, action):
    try:
        if action in {"cancel", "stop"}:
            queue().cancel(id)
        elif action == "retry":
            queue().retry(id)
            queue().start()
        elif action == "repeat":
            queue().repeat(id)
            queue().start()
        elif action == "delete":
            queue().delete(id)
        else:
            return "No such action.", 404
    except ValueError as exc:
        return render_template("render_jobs.html", jobs=queue().jobs(), error=str(exc)), 400
    return redirect(url_for("render_jobs.page"))


def download(data, filename):
    return Response(json.dumps(data, ensure_ascii=False, indent=2), mimetype="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@bp.get("/<id>/recipe")
def recipe(id):
    try:
        job = queue().store.get(id, "render")
        return download(queue().recipe(job), f"render-{id}.json")
    except (ValueError, OSError):
        return {"error": "This recipe no longer exists."}, 404


def validate_preset(data):
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError("Choose a Reel Factory preset with schema 1.")
    name, values = data.get("name"), data.get("settings")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError("Give the preset a name of 1 to 80 characters.")
    allowed = set(SETTINGS) | {"lang", "aspect"}
    required = allowed - set(OPTIONAL_SETTINGS)
    if not isinstance(values, dict) or not required <= set(values) <= allowed:
        raise ValueError("This preset has missing or unsupported settings.")
    selection = values.get("visual_effects", "none")
    if not isinstance(selection, str) or selection not in effects.PRESETS:
        raise ValueError("Choose a valid visual effects option in the preset.")
    if "effect_strength" in values:
        if type(values["effect_strength"]) not in (int, float):
            raise ValueError("Choose a valid visual effect intensity in the preset.")
        effects.parse_strength(values["effect_strength"])
    for key, choices in (("tts", TTS_CHOICES), ("preset", PRESETS),
                         ("template", [""] + templates.available()),
                         ("voice_rate", ["", "-10%", "+0%", "+6%"])):
        if not isinstance(values[key], str) or values[key] not in choices:
            raise ValueError(f"Choose a supported {key} in the preset.")
    if (not isinstance(values["voice_delivery"], str) or len(values["voice_delivery"]) > 1500
            or type(values["no_music"]) is not bool):
        raise ValueError("Invalid voice or music settings in this preset.")
    if "whatsapp_safe" in values and type(values["whatsapp_safe"]) is not bool:
        raise ValueError("Choose a valid WhatsApp-ready setting in the preset.")
    for key, choices in (("lang", LANGS), ("aspect", ASPECTS)):
        if (not isinstance(values[key], list) or not values[key] or len(values[key]) > len(choices)
                or any(not isinstance(v, str) or v not in choices for v in values[key])):
            raise ValueError(f"Choose valid {key} values in the preset.")
    return {"schema": 1, "name": name.strip(), "settings": values}


@bp.get("/presets")
def presets():
    return {"presets": queue().store.list("preset")}


@bp.post("/presets")
def save_preset():
    if request.content_length and request.content_length > 32768:
        return {"error": "Preset files must be smaller than 32 KB."}, 413
    try:
        data = validate_preset(request.get_json(silent=True))
        if len(queue().store.list("preset")) >= 100:
            raise ValueError("You can save up to 100 presets. Delete an old preset first.")
        return queue().store.add("preset", data), 201
    except ValueError as exc:
        return {"error": str(exc)}, 400


@bp.get("/presets/<id>")
def export_preset(id):
    try:
        data = queue().store.get(id, "preset")
        return download({k: data[k] for k in ("schema", "name", "settings")}, "reel-factory-preset.json")
    except ValueError as exc:
        return {"error": str(exc)}, 404


@bp.post("/presets/<id>/delete")
def delete_preset(id):
    with queue().store.connection() as db:
        db.execute("DELETE FROM records WHERE id=? AND kind='preset'", (id,))
    return {"deleted": True}


def recipe_form(recipe):
    """The build editor's own form fields for a saved recipe.

    Reopening goes through exactly the fields a reviewed build posts, so the
    editor restores it with its normal JS-off path: one plain run per
    language as ``seg_*_<lang>``, and picked versions (``variant_tag`` _vN)
    as ``ver<N-1>_seg_*`` plus their ``build_versions`` marker. Anything
    malformed raises ValueError rather than half-filling the page.
    """
    if not isinstance(recipe, dict) or not isinstance(recipe.get("runs"), list) or not recipe["runs"]:
        raise ValueError("This recipe has no scripts.")
    settings = recipe.get("settings") if isinstance(recipe.get("settings"), dict) else {}
    aspects = [a for a in recipe.get("aspects") or [] if a in ASPECTS]
    form = MultiDict()
    langs, plain = [], set()
    for run in recipe["runs"]:
        if not isinstance(run, dict) or run.get("lang") not in LANGS or not isinstance(run.get("segments"), list):
            raise ValueError("This recipe has a script in an unknown format.")
        lang, tag = run["lang"], str(run.get("variant_tag") or "")
        version = re.fullmatch(r"_v([1-9]\d?)", tag)
        if version:
            prefix = f"ver{int(version.group(1)) - 1}_"
            form.add("build_versions", f"{lang}:{int(version.group(1)) - 1}")
        elif lang in plain:
            continue  # one plain script per language is all the editor holds
        else:
            prefix = ""
            plain.add(lang)
        if trace_id := fact_check.clean_trace_id(run.get("trace_id")):
            form.add(f"{prefix}script_trace_id_{lang}", trace_id)
        photos = run.get("photos") if isinstance(run.get("photos"), list) else []
        for index, segment in enumerate(run["segments"]):
            if not isinstance(segment, dict):
                raise ValueError("This recipe has a script in an unknown format.")
            form.add(f"{prefix}seg_role_{lang}", str(segment.get("role") or "custom"))
            form.add(f"{prefix}seg_vo_{lang}", str(segment.get("vo") or ""))
            form.add(f"{prefix}seg_overlay_{lang}", str(segment.get("overlay") or ""))
            form.add(f"{prefix}seg_photo_{lang}", str(photos[index]) if index < len(photos) else "")
        if lang not in langs:
            langs.append(lang)
    for lang in langs:
        form.add("lang", lang)
    for aspect in aspects or ["9:16"]:
        form.add("aspect", aspect)
    for key in ("tts", "preset", "voice_rate", "voice_delivery", "visual_effects"):
        if isinstance(settings.get(key), str):
            form[key] = settings[key]
    template = settings.get("template")
    form["template"] = template if isinstance(template, str) else ""
    if isinstance(settings.get("effect_strength"), (int, float)):
        form["effect_strength"] = str(settings["effect_strength"])
    if settings.get("no_music") is True:
        form["no_music"] = "on"
    if settings.get("whatsapp_safe") is True:
        form["whatsapp_safe"] = "on"
    return form


@bp.get("/<id>/reopen")
def reopen(id):
    """Open a job's exact reviewed inputs in the build editor, without saving
    them anywhere: the product's own files are never written."""
    from .app import _safe_product_dir

    def failed(message, status):
        return render_template("render_jobs.html", jobs=queue().jobs(), error=message), status

    try:
        job = queue().store.get(id, "render")
    except ValueError:
        return failed("This render job no longer exists.", 404)
    slug = job.get("slug", "")
    products_root = current_app.config["PRODUCTS_ROOT"]
    folder = _safe_product_dir(products_root, slug) if isinstance(slug, str) else None
    if folder is None or not (folder / "product.yaml").is_file():
        return failed(f"The product “{slug}” no longer exists, so this job cannot be reopened. "
                      "Download its recipe to keep the script.", 404)
    try:
        recipe = queue().recipe(job)
        form = recipe_form(recipe)
    except (OSError, ValueError) as exc:
        message = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError) else ""
        return failed(message or "This job’s saved recipe is missing or damaged, so it cannot be reopened.", 400)
    on_disk = {p.name for p in (folder / "photos").iterdir() if p.is_file()} if (folder / "photos").is_dir() else set()
    wanted = [v for k, vs in form.lists() if re.fullmatch(r"(ver\d+_)?seg_photo_\w+", k) for v in vs if v]
    missing = sorted(set(wanted) - on_disk)
    try:
        return current_app.extensions["open_build_editor"](
            slug, form, reopened_job=job, reopened_missing=missing)
    except (OSError, ValueError) as exc:
        return failed(str(exc), 400)
