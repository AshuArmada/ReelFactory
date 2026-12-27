"""Core video build pipeline turning product media and scripts into MP4 exports."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import tempfile

from ..domain import fact_check, looks as templates
from ..observability import telemetry
from ..providers.tts import voice
from ..scripting import template_writer as copywriter
from . import subtitles
from ..domain.models import Brand, Product
from .render import (
    ASPECTS, PRESET_CRF, Shot, WHATSAPP_MAX_BYTES, WHATSAPP_WARN_SECONDS,
    end_card as make_end_card, is_video, photo_notes, plan as plan_shots, probe_photos, render,
    whatsapp_size,
)
from ..scripting.service import build_segments, draft_session
from ..storage import atomic_text, file_lock

TTS_CHOICES = ["edge", "gtts", "gemini", "elevenlabs", "silent"]
PRESETS = list(PRESET_CRF)


def _effective_intent(prod: Product, brand: Brand, args) -> str:
    return getattr(args, "intent", None) or prod.resolve_intent(brand)


def _script_tag(source: str, intent: str = "") -> str:
    writer = {"ai": "Gemini script", "local": "local model script", "inception": "Inception script"}.get(source)
    bits = [b for b in (writer, f"intent: {intent}" if intent else "") if b]
    return f"  ({', '.join(bits)})" if bits else ""


def _warn(args, message: str) -> None:
    """Print a non-fatal note; the web UI also collects it via ``args.warnings``."""
    print(f"   warning: {message}")
    notes = getattr(args, "warnings", None)
    if isinstance(notes, list) and message not in notes:
        notes.append(message)


def _write_claims(video: Path, prod: Product, brand: Brand, lang: str, segments, variant_tag: str,
                  creative: dict | None = None, run_id=None) -> None:
    """Write `<video>.claims.json` sidecar with grounded-claim checks and creative tags."""
    run = {"lang": lang, "variant_tag": variant_tag, "creative": creative or {},
           "segments": [{"role": s.role, "vo": s.vo, "overlay": s.overlay} for s in segments]}
    try:
        manifest = fact_check.claims_manifest(prod, brand, [run], trace_id=telemetry.current_trace_id())
        if run_id:
            manifest["run_id"] = run_id
        atomic_text(video.with_suffix(".claims.json"), json.dumps(
            manifest,
            ensure_ascii=False, indent=2))
    except (OSError, TypeError, ValueError) as exc:
        print(f"   note: could not write the claims record ({exc})")


def shot_photos(prod: Product, count: int, photo_names=None):
    """Select or cycle one photo/clip path for each script segment."""
    defaults = prod.default_photos
    if not defaults and count:
        by_name = {p.name: p for p in prod.photos}
        if photo_names and len(photo_names) == count and all(name in by_name for name in photo_names):
            return [by_name[name] for name in photo_names]
        raise ValueError("Choose scene media explicitly to include generated AI clips, or add a product photo.")
    fallback = [defaults[i % len(defaults)] for i in range(count)]
    if prod.collection_members:
        from ..domain.product_sets import scene_photos
        by_name = {p.name: p for p in prod.photos}
        collection_defaults = scene_photos(prod, photo_names)
        fallback = [by_name[collection_defaults[min(i, len(collection_defaults) - 1)]] for i in range(count)]
    if not photo_names:
        return fallback
    by_name = {p.name: p for p in prod.photos}
    return [
        by_name.get(photo_names[i] if i < len(photo_names) else "", fallback[i])
        for i in range(count)
    ]


_shot_photos = shot_photos


def _free_path(outdir: Path, stem: str, suffix: str) -> Path:
    """Return an unused filename under ``outdir`` (`stem.mp4`, `stem_2.mp4`, ...)."""
    n = 1
    while True:
        candidate = outdir / f"{stem}{'' if n == 1 else '_' + str(n)}{suffix}"
        try:
            with candidate.open("xb"):
                pass
            return candidate
        except (FileExistsError, IsADirectoryError):
            n += 1
        except PermissionError:
            if not candidate.exists():
                raise
            n += 1


def _describe(prod: Product, tpl, segments) -> None:
    n_clips = sum(1 for p in prod.photos if is_video(p))
    sources = (f"{len(prod.photos) - n_clips} photo(s) + {n_clips} clip(s)"
               if n_clips else f"{len(prod.photos)} photo(s)")
    print(f"   {len(segments)} segments, {sources}, '{tpl.name}' look")
    on_screen = len(segments) - (1 if tpl.end_card else 0)
    reused = on_screen - len(prod.photos)
    if reused > 0:
        print(f"   {reused} photo(s) will be shown twice -- add more for more variety")


def _render_variant(prod: Product, brand: Brand, lang: str, aspects, outroot: Path,
                    args, tpl, segments, variant_tag: str = "", photo_names=None,
                    writer: str | None = None):
    whatsapp = bool(getattr(args, "whatsapp_safe", False))
    tmp = Path(tempfile.mkdtemp(prefix=f"rf_{prod.slug}_{lang}_"))
    outdir = outroot / prod.slug
    outdir.mkdir(parents=True, exist_ok=True)
    written = []
    try:
        voice_label = brand.gemini_voice if args.tts == "gemini" else brand.voice(lang)
        if args.tts == "elevenlabs":
            voice_label = getattr(brand, f"elevenlabs_voice_{lang}", "")
        print(f"   voicing with '{args.tts}' ({voice_label})")
        telemetry.event("Narration configuration", backend=args.tts, language=lang, segments=len(segments))
        with telemetry.stage("Synthesize narration", span_name="narration", backend=args.tts,
                             lines=len(segments), characters=sum(len(segment.vo) for segment in segments)) as span:
            clips = voice.synthesize(
                [s.vo for s in segments], lang, brand.voice(lang),
                getattr(args, "voice_rate", "") or brand.rate(lang),
                tmp / "vo", backend=args.tts,
                gemini_voice=brand.gemini_voice, gemini_model=brand.gemini_tts_model,
                gemini_key=getattr(args, "gemini_key", None),
                gemini_backup_key=getattr(args, "gemini_backup_key", None),
                elevenlabs_voice=getattr(brand, f"elevenlabs_voice_{lang}", ""),
                elevenlabs_model=brand.elevenlabs_model,
                delivery=getattr(args, "voice_delivery", "") or brand.voice_delivery or voice.DEFAULT_DELIVERY,
            )
            telemetry.event("Narration ready", backend=args.tts, language=lang, clips=len(clips),
                            speech_seconds=round(sum(c.duration for c in clips), 2))
            span.details["speech_seconds"] = round(sum(clip.duration for clip in clips), 2)
        gaps = voice.pauses_for([s.role for s in segments])
        bpm = brand.music_bpm if (brand.music and not getattr(args, "no_music", False)) else 0.0
        shot_lens, timings, pauses = plan_shots(
            [c.duration for c in clips], gaps, tpl.transition_seconds,
            bpm=bpm, beat_offset=brand.music_offset,
        )
        if bpm:
            print(f"   cuts pulled onto the beat at {bpm:g} bpm")
        if whatsapp:
            runtime = sum(shot_lens) - tpl.transition_seconds * max(0, len(shot_lens) - 1)
            print(f"   WhatsApp-ready export: 720p, sized to stay under "
                  f"{WHATSAPP_MAX_BYTES // (1024 * 1024)} MB")
            if runtime > WHATSAPP_WARN_SECONDS:
                _warn(args, f"This video runs {runtime:.0f}s. WhatsApp Status plays only the first "
                            f"{WHATSAPP_WARN_SECONDS:.0f}s; trim the script if it is meant for Status.")
        track = voice.concat(clips, tmp / "voice.wav", pauses)
        photos = shot_photos(prod, len(segments), photo_names)
        use_end_card = tpl.end_card and (not prod.collection_members or segments[-1].role == "cta")

        cues = [subtitles.Cue(s.role, s.overlay, c.words) for s, c in zip(segments, clips)]
        accent_at = [t[0] for s, t in zip(segments, timings) if s.role in ("price", "offer")]
        timed = sum(1 for c in cues if c.words and c.role in subtitles.KARAOKE_ROLES)
        if timed:
            print(f"   {timed} caption(s) timed word by word")

        for aspect in aspects:
            if callable(getattr(args, "cancelled", None)) and args.cancelled():
                print("   stopping after the last completed video")
                break
            w, h = ASPECTS[aspect]
            if getattr(args, "preview", False):
                scale = min(1.0, 640 / max(w, h))
                w, h = max(2, round(w * scale / 2) * 2), max(2, round(h * scale / 2) * 2)
            if whatsapp:
                w, h = whatsapp_size(w, h)
            tag = aspect.replace(":", "x")
            ass = subtitles.write(
                tmp / f"text_{tag}.ass",
                cues, timings, w, h,
                brand.primary_color, brand.text_color, lang,
                font=brand.font_hi if lang == "hi" else brand.font_en,
                kicker=brand.name if brand.watermark and not brand.logo else None,
                end_card=use_end_card,
            )
            shots = [Shot(p, d) for p, d in zip(photos, shot_lens)]
            if use_end_card and shots:
                card = make_end_card(w, h, tmp, brand.secondary_color)
                shots[-1] = Shot(card, shots[-1].duration, still=True)
            suffix = "_wa" if whatsapp else ""
            dest = _free_path(outdir, f"{prod.slug}_{lang}{variant_tag}_{tag}{suffix}", ".mp4")
            print(f"   rendering {aspect} -> {dest.name}")
            staging = None
            try:
                with tempfile.NamedTemporaryFile(dir=outdir, prefix=".render-", suffix=".mp4", delete=False) as stream:
                    staging = Path(stream.name)
                if callable(getattr(args, "on_video_start", None)):
                    args.on_video_start()
                render(
                    shots, ass, track, staging, (w, h), tmp,
                    logo=brand.logo,
                    music=None if getattr(args, "no_music", False) else brand.music,
                    music_volume=brand.music_volume,
                    scrim_color=brand.secondary_color,
                    preset=getattr(args, "preset", "medium"),
                    crf=getattr(args, "crf", None),
                    template=tpl,
                    accent_times=accent_at,
                    whatsapp_safe=whatsapp,
                )
                os.replace(staging, dest)
            except BaseException:
                dest.unlink(missing_ok=True)
                raise
            finally:
                if staging is not None:
                    staging.unlink(missing_ok=True)
            written.append(dest)
            if whatsapp and dest.stat().st_size > WHATSAPP_MAX_BYTES:
                _warn(args, f"{dest.name} came out at {dest.stat().st_size / (1024 * 1024):.1f} MB, over "
                            "WhatsApp's 16 MB limit; a shorter script will fit.")
            if not getattr(args, "preview", False):
                creative = {
                    "template": tpl.name, "lang": lang, "aspect": aspect, "variant_tag": variant_tag,
                    "writer": writer if writer is not None else getattr(args, "script", "template"),
                    "whatsapp_safe": whatsapp,
                }
                _write_claims(dest, prod, brand, lang, segments, variant_tag, creative, getattr(args, "run_id", None))
            if getattr(args, "preview_results", None) is not None:
                args.preview_results.append({
                    "path": dest, "lang": lang, "aspect": aspect,
                    "scenes": [
                        {"start": timing[2], "photo": photo.name,
                         "end_card": bool(use_end_card and i == len(segments) - 1)}
                        for i, (timing, photo) in enumerate(zip(timings, photos))
                    ],
                })
            telemetry.event("Video saved", aspect=aspect, filename=dest.name)

        cap = outdir / f"{prod.slug}_{lang}_caption.txt"
        with file_lock(cap):
            atomic_text(cap, copywriter.caption(prod, brand, lang))
        written.append(cap)
    finally:
        if getattr(args, "keep_temp", False):
            print(f"   temp kept at {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    return written


@telemetry.traced("Build reel")
@draft_session()
def build_one(prod: Product, brand: Brand, lang: str, aspects, outroot: Path, args,
              segments=None, variant_tag: str = "", photo_names=None, writer: str | None = None):
    """Render every requested aspect ratio of one product in one language."""
    with telemetry.workspace(getattr(args, "root", None)), telemetry.trace(
        "reel.render", product_slug=prod.slug, language=lang,
        writer=writer or getattr(args, "script", "template"),
        script_trace_id=getattr(segments, "trace_id", None),
    ) as trace:
        try:
            written = _build_one(prod, brand, lang, aspects, outroot, args,
                                 segments, variant_tag, photo_names, writer)
        except Exception:
            telemetry.score("render_success", False)
            raise
        videos = [path for path in written if path.suffix.lower() == ".mp4"]
        trace.details["outputs"] = len(videos)
        telemetry.score("render_success", bool(videos))
        if videos:
            try:
                size_ok = all(path.stat().st_size <= WHATSAPP_MAX_BYTES for path in videos)
            except OSError:
                pass  # A concurrently removed output has no known size.
            else:
                telemetry.score("whatsapp_size_ok", size_ok)
        return written


def _build_one(prod, brand, lang, aspects, outroot, args, segments, variant_tag, photo_names, writer):
    edited = segments is not None
    if lang not in copywriter.LANGS or not aspects or any(aspect not in ASPECTS for aspect in aspects):
        raise ValueError("Choose a valid language and output shape.")
    telemetry.event("Build configuration", product=prod.slug, language=lang, aspects=",".join(aspects),
                    narration=args.tts, edited_script=edited)
    print(f"\n>> {prod.slug} [{lang}]"
          + ("  (edited script)" if edited else _script_tag(getattr(args, "script", "template"))))
    selected_media = shot_photos(prod, len(segments), photo_names) if edited else prod.default_photos
    if not selected_media:
        raise ValueError("Choose scene media explicitly to include generated AI clips, or add a product photo.")
    sizes = probe_photos([p for p in selected_media if not is_video(p)])
    for note in photo_notes(sizes, ASPECTS[aspects[0]]):
        for problem in note.problems:
            print(f"   note: {note.name} ({note.width}x{note.height}) — {problem}")
    tpl = getattr(args, "render_template", None)
    if tpl is None:
        tpl = templates.with_effects(
            templates.load(getattr(args, "template", None) or prod.resolve_template(brand)),
            getattr(args, "visual_effects", None), getattr(args, "effect_strength", None))
    wanted = 1 if edited else max(1, int(getattr(args, "variants", 1) or 1))

    written, seen = [], []
    for v in range(wanted):
        draft = segments if edited else build_segments(prod, brand, lang, args, v)
        spoken = [s.vo for s in draft]
        if spoken in seen:
            print(f"   variant {v + 1} came out the same as an earlier one, skipping")
            continue
        if not seen:
            _describe(prod, tpl, draft)
        seen.append(spoken)
        if wanted > 1:
            print(f"   -- variant {v + 1}: \"{draft[0].vo}\"")
        tag = variant_tag or ("" if v == 0 else f"_v{v + 1}")
        picks = photo_names
        if prod.collection_members:
            from ..domain.product_sets import render_photos
            picks = render_photos(prod, draft, photo_names)
        with telemetry.stage("Render version", script_trace_id=getattr(draft, "trace_id", None)):
            written += _render_variant(
                prod, brand, lang, aspects, outroot, args, tpl, draft, tag,
                photo_names=picks, writer=writer,
            )
    return written
