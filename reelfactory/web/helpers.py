"""Shared constants, form parsers, and filesystem helpers for the web UI."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import types
import zlib
from dataclasses import asdict, replace
from datetime import datetime
from functools import partial
from pathlib import Path

import yaml
from flask import render_template, request
from werkzeug.utils import secure_filename

from ..domain import effects as rf_effects, fact_check, looks as rf_templates
from ..domain.media_rules import ASPECTS, RenderError
from ..domain.models import (
    Brand, CTA_ACTIONS, IMAGE_EXTS, INTENTS, MEDIA_EXTS, Product, TONES, VIDEO_EXTS,
    next_photo_index, order_photos, read_yaml, write_yaml,
)
from ..pipeline.build import PRESETS, TTS_CHOICES, shot_photos
from ..pipeline.options import RenderOptions, WriterOptions
from ..pipeline.render import photo_advice, validate_photos, validate_video
from ..providers.stock import stock
from ..providers.tts import voice as rf_voice
from ..providers.tts.voice import TTSError
from ..scripting import service as scripting_service, template_writer as copywriter
from ..scripting.brief import ALL_ROLES
from ..scripting.template_writer import Segment
from ..storage import atomic_text, file_lock
from ..storage import catalog as importer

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


def _app_attr(name: str, fallback):
    app_mod = sys.modules.get("reelfactory.web.app")
    return getattr(app_mod, name, fallback) if app_mod is not None else fallback


def _write_yaml(path: Path, data) -> None:
    _app_attr("write_yaml", write_yaml)(path, data)


def _save_scripts(products_root: Path, slug: str, runs,
                  writer: str = "", instructions: str = "") -> None:
    """Publish all selected versions in one atomic, serialized library update."""
    p = _saved_scripts_path(products_root, slug)
    with file_lock(p):
        data = _app_attr("_load_saved_scripts", _load_saved_scripts)(products_root, slug)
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
        _write_yaml(p, data)


def _delete_saved_script(products_root: Path, slug: str, lang: str, index: int) -> bool:
    p = _saved_scripts_path(products_root, slug)
    with file_lock(p):
        data = _app_attr("_load_saved_scripts", _load_saved_scripts)(products_root, slug)
        entries = data.get(lang, [])
        if 0 <= index < len(entries):
            del entries[index]
            if entries:
                data[lang] = entries
            else:
                data.pop(lang, None)
            _write_yaml(p, data)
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


# A note for one line, not a brief for the whole script.
LINE_NOTE_MAX_CHARS = 500
LINE_REWRITE_MAX_SCENES = 100


def _json_segments(rows) -> list:
    """Script rows sent by build-rail.js, blank ones included so that indexes
    match the page."""
    if not isinstance(rows, list) or not 1 <= len(rows) <= LINE_REWRITE_MAX_SCENES:
        raise ValueError("Send the script scenes with this request.")
    segments = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Send the script scenes with this request.")
        role, vo, overlay = (row.get(key, "") for key in ("role", "vo", "overlay"))
        if not all(isinstance(value, str) and len(value) <= 5000 for value in (role, vo, overlay)):
            raise ValueError("Every scene needs its spoken line and caption as text.")
        segments.append(Segment(role if role in SEGMENT_ROLES else "custom", vo, overlay))
    return segments


def _rewrite_line_target(value: str):
    """``(prefix, lang, index)`` from a row button's ``hi:2`` or ``ver1_hi:2``."""
    match = re.fullmatch(rf"(ver\d{{1,2}}_)?({'|'.join(LANGS)}):(\d{{1,3}})", value or "")
    if not match:
        raise ValueError("Choose a line to rewrite.")
    return match.group(1) or "", match.group(2), int(match.group(3))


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
