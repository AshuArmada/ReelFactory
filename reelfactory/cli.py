"""Command line entry point.

    python -m reelfactory script  products/my-rack          preview the copy
    python -m reelfactory photos  products/my-rack -q rack  fetch free stock photos
    python -m reelfactory build   products/my-rack          render videos
    python -m reelfactory import  catalog.csv --write       create products from a sheet
    python -m reelfactory plan    products --start tomorrow generate a schedule
    python -m reelfactory queue                             see what is scheduled
    python -m reelfactory run                               render + publish what is due
"""
from __future__ import annotations

from .observability import telemetry

import argparse
import json
import os
import dataclasses
import shutil
import sys
import tempfile
import zlib
from datetime import datetime, timedelta
from pathlib import Path

from .runtime import paths
from .jobs import calendar_queue as cal
from .scripting import template_writer as copywriter
from .providers.stock import stock
from .providers.tts import voice
from .domain import effects, looks as templates
from .pipeline import subtitles
from .domain.models import Brand, INTENTS, Product
from .providers.llm.gemini import GeminiError
from .providers.llm.inception import HostedScriptError
from .providers.llm.local import LocalLLMError
from .pipeline.build import (
    PRESETS, TTS_CHOICES, _describe, _effective_intent, _free_path, _render_variant,
    _script_tag, _shot_photos, _warn, _write_claims, build_one,
)
from .domain.media_rules import ASPECTS, RenderError
from .pipeline.render import PRESET_CRF, is_video
from .jobs.runner import Runner
from .scripting.service import (
    SCRIPT_CHOICES, build_segment_variants as _build_segment_variants,
    build_segments as _build_segments, draft_session,
)
from .providers.stock.stock import StockError
from .providers.tts.voice import TTSError

ROOT = paths.default_workspace()
WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


def _utf8_console() -> None:
    """Make Hindi and symbols printable in Windows' legacy console codepages.

    ``reconfigure`` is available on normal text streams, but not necessarily
    on streams replaced by a test runner or embedding application.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def main(argv=None) -> int:
    _utf8_console()
    ap = argparse.ArgumentParser(
        prog="reelfactory", description="Turn product photos into narrated social videos."
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("script", help="print the generated copy without rendering")
    s.add_argument("products", nargs="+")
    s.add_argument("--brand", default=str(ROOT / "brand.yaml"))
    s.add_argument("--lang", default="hi,en")
    _script_flags(s)

    f = sub.add_parser("photos", help="find free stock photos and add them to a product")
    f.add_argument("product", nargs="?", help="product folder to add the photos to")
    f.add_argument("--query", "-q", required=True, help="what to search for, e.g. 'steel shelving'")
    f.add_argument("--count", "-n", type=int, default=8, help="how many photos to fetch")
    f.add_argument("--source", default=",".join(stock.SOURCES),
                   help=f"comma separated: {','.join(stock.SOURCES)}")
    f.add_argument("--orientation", default=stock.DEFAULT_ORIENTATION, choices=list(stock.ORIENTATIONS),
                   help="reels are tall, so 'portrait' is the default")
    f.add_argument("--sharp", action="store_true",
                   help="skip anything too small to stay sharp in a 9:16 reel")
    f.add_argument("--list", action="store_true", dest="list_only",
                   help="show what the search found and download nothing")
    f.add_argument("--to", metavar="DIR", help="download into this folder instead of a product")
    f.add_argument("--pexels-key", default=None,
                   help="defaults to the PEXELS_API_KEY environment variable")
    f.add_argument("--pixabay-key", default=None,
                   help="defaults to the PIXABAY_API_KEY environment variable")

    b = sub.add_parser("build", help="render videos for one or more products")
    b.add_argument("products", nargs="+", help="folder(s) with product.yaml and photos/")
    b.add_argument("--brand", default=str(ROOT / "brand.yaml"))
    b.add_argument("--lang", default="hi,en", help="comma separated: hi,en")
    b.add_argument("--aspect", default="9:16", help=f"comma separated: {','.join(ASPECTS)}")
    _render_flags(b)
    b.add_argument("--out", default=str(ROOT / "out"))
    b.add_argument("--keep-temp", action="store_true", help="keep intermediates for debugging")

    im = sub.add_parser("import", help="create products from a CSV/TSV catalog (preview unless --write)")
    im.add_argument("file", help="a .csv or .tsv file, one product per row")
    im.add_argument("--products", default=str(ROOT / "products"), help="where product folders go")
    im.add_argument("--write", action="store_true",
                    help="create the product folders; without it nothing is written")

    p = sub.add_parser("plan", help="generate calendar entries for a set of products")
    p.add_argument("products", nargs="+")
    p.add_argument("--start", default="tomorrow", help="'today', 'tomorrow' or YYYY-MM-DD")
    p.add_argument("--time", default="19:00", help="posting time, HH:MM")
    p.add_argument("--days", default="mon,wed,fri", help="which weekdays to post on")
    p.add_argument("--lang", default="hi")
    p.add_argument("--aspect", default="9:16")
    p.add_argument("--platform", default="dryrun", choices=list(cal.PLATFORMS))
    p.add_argument("--repeat", type=int, default=1, help="how many passes over the products")
    p.add_argument("--write", metavar="FILE", help="append the entries to this file")

    q = sub.add_parser("queue", help="show the schedule and what has already gone out")
    q.add_argument("--calendar", default=str(ROOT / "calendar.yaml"))
    q.add_argument("--state", default=str(ROOT / "out" / "queue_state.json"))
    q.add_argument("--all", action="store_true", help="include entries already dealt with")
    q.add_argument("--grace", type=int, default=48, help="match the value used by 'run'")

    r = sub.add_parser("run", help="render and publish everything that is due")
    r.add_argument("--calendar", default=str(ROOT / "calendar.yaml"))
    r.add_argument("--state", default=str(ROOT / "out" / "queue_state.json"))
    r.add_argument("--brand", default=str(ROOT / "brand.yaml"))
    r.add_argument("--products", default=str(ROOT / "products"))
    r.add_argument("--out", default=str(ROOT / "out"))
    r.add_argument("--drop", default=str(ROOT / "to_post"), help="folder for 'folder' posts")
    r.add_argument("--now", help="pretend it is this time, for testing")
    r.add_argument("--lookahead", type=int, default=2, help="days ahead to pre-render")
    r.add_argument("--grace", type=int, default=48, help="skip posts missed by more than this")
    r.add_argument("--retries", type=int, default=3)
    r.add_argument("--prepare-only", action="store_true", help="render ahead, publish nothing")
    _render_flags(r)

    w = sub.add_parser("serve", help="start the local web UI for entering products and photos")
    w.add_argument("--brand", default=str(ROOT / "brand.yaml"))
    w.add_argument("--products", default=str(ROOT / "products"))
    w.add_argument("--out", default=str(ROOT / "out"))
    w.add_argument("--host", default="127.0.0.1")
    w.add_argument("--port", type=int, default=5000)
    w.add_argument("--debug", action="store_true")

    d = sub.add_parser("desktop", help="launch Reel Factory in a standalone desktop window")
    d.add_argument("--workspace", help="writable folder for brand.yaml, products, and outputs")
    d.add_argument("--brand")
    d.add_argument("--products")
    d.add_argument("--out")
    d.add_argument("--debug", action="store_true")

    args = ap.parse_args(argv)
    try:
        brand_path = getattr(args, "brand", None)
        with telemetry.workspace(Path(brand_path).resolve().parent if brand_path else None):
            return DISPATCH[args.cmd](args)
    except (ValueError, FileNotFoundError, TTSError, RenderError, GeminiError,
            LocalLLMError, HostedScriptError, StockError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        if args.cmd != "desktop":
            from .observability.langfuse_sink import flush
            flush()


def _render_flags(parser) -> None:
    parser.add_argument("--tts", default="edge", choices=TTS_CHOICES,
                         help="'gemini' needs GEMINI_API_KEY; 'elevenlabs' needs ELEVENLABS_API_KEY and a brand voice ID")
    parser.add_argument("--preset", default="medium", choices=PRESETS,
                         help="how hard to work on the encode; each preset carries a "
                              "matching quality level, so slower really does look better")
    parser.add_argument("--crf", type=int, default=None, metavar="N",
                         help="override the quality the preset chose. Lower is better "
                              "and bigger: 16 is excellent, 23 is a rough draft.")
    parser.add_argument("--no-music", action="store_true")
    parser.add_argument("--whatsapp", action="store_true", dest="whatsapp_safe",
                         help="WhatsApp-ready export: 720p, capped bitrate, aimed at under 16 MB")
    parser.add_argument("--template", default=None, choices=templates.available(),
                         help="visual look, overriding product.yaml and brand.yaml")
    parser.add_argument("--visual-effects", default=None, choices=list(effects.PRESETS),
                         help="optional light effects added to any reel look; 'none' disables them")
    parser.add_argument("--effect-strength", default=0.7, type=effects.parse_strength,
                         help="visual effect intensity from 0 to 1 (default: 0.7)")
    _script_flags(parser)


def _script_flags(parser) -> None:
    parser.add_argument("--script", default="template", choices=SCRIPT_CHOICES,
                         help="'template' (offline, free), 'ai' (Gemini-written) "
                              "or 'local' (Ollama/LM Studio), 'inception' (English only)")
    parser.add_argument("--gemini-key", default=None,
                         help="Gemini API key; defaults to the GEMINI_API_KEY environment variable")
    parser.add_argument("--gemini-backup-key", default=None,
                         help="Second Gemini key, used automatically if the primary key hits a quota limit")
    parser.add_argument("--local-url", default=None,
                         help="Base URL of the local model server; defaults to brand.yaml's "
                              "local_base_url (http://localhost:11434/v1, Ollama's default)")
    parser.add_argument("--local-model", default=None,
                         help="Model name to request from the local server; defaults to brand.yaml's "
                              "local_script_model")
    parser.add_argument("--local-key", default=None,
                         help="API key for the local server, if it requires one (most don't); "
                              "defaults to the LOCAL_LLM_API_KEY environment variable")
    parser.add_argument("--variants", type=int, default=1, metavar="N",
                         help="render N versions with different opening lines, to see "
                              "which hook performs; the first keeps the usual filename")
    parser.add_argument("--intent", default=None, choices=sorted(INTENTS),
                         help="what this video is for, overriding product.yaml: "
                              + "; ".join(f"{k} ({v})" for k, v in INTENTS.items()))
    parser.add_argument("--steer", default=None, metavar="NOTE",
                         help="a plain-language note telling the writer what to change, e.g. "
                              "\"shorter, and lead with the price\". Applies to --script "
                              "ai/local/inception; the offline template writer ignores it.")


# --------------------------------------------------------------------- commands


@draft_session()
def cmd_script(args) -> int:
    args.root = Path(args.brand).resolve().parent
    brand = Brand.load(args.brand)
    langs = _split(args.lang, copywriter.LANGS, "language")
    for prod in [Product.load(x) for x in _expand(args.products)]:
        for lang in langs:
            wanted = max(1, int(getattr(args, "variants", 1) or 1))
            seen = []
            for v in range(wanted):
                segments = _build_segments(prod, brand, lang, args, v)
                spoken = [s.vo for s in segments]
                if spoken in seen:
                    continue        # no new opening to show
                seen.append(spoken)
                print("=" * 58)
                tag = _script_tag(args.script, _effective_intent(prod, brand, args))
                label = f"  variant {v + 1}" if wanted > 1 else ""
                print(f"{prod.slug}  [{lang}]{tag}{label}")
                print("=" * 58)
                for i, seg in enumerate(segments, 1):
                    print(f"{i:2d}. ({seg.role}) {seg.vo}")
                    print(f"     on screen: {seg.overlay}")
                print()
            print("--- caption ---")
            print(copywriter.caption(prod, brand, lang))
            print()
    return 0


def cmd_build(args) -> int:
    args.root = Path(args.brand).resolve().parent
    brand = Brand.load(args.brand)
    langs = _split(args.lang, copywriter.LANGS, "language")
    aspects = _split(args.aspect, ASPECTS, "aspect ratio")
    products = [Product.load(x) for x in _expand(args.products)]
    _warn_font(langs, brand)

    outroot = Path(args.out)
    outroot.mkdir(parents=True, exist_ok=True)
    made, failed = [], []
    for prod in products:
        for lang in langs:
            try:
                made += build_one(prod, brand, lang, aspects, outroot, args)
            except (TTSError, RenderError, ValueError, FileNotFoundError, GeminiError, LocalLLMError, HostedScriptError) as exc:
                failed.append(f"{prod.slug} [{lang}]: {exc}")
                print(f"\n  FAILED {prod.slug} [{lang}]\n  {exc}\n", file=sys.stderr)

    print("\n" + "=" * 58)
    for f in made:
        print(f"  ready  {f}")
    if failed:
        print(f"\n  {len(failed)} build(s) failed:")
        for f in failed:
            print(f"    - {f}")
    print("=" * 58)
    return 1 if failed else 0


def cmd_photos(args) -> int:
    """Search Pexels/Pixabay and drop the results into a product's photos/.

    Prints what each photo will look like in a reel *before* downloading it,
    using the same rule the product page and the build both use -- there is no
    point filling a folder with photos the renderer is going to have to blow
    up 2x."""
    if bool(args.product) == bool(args.to):
        raise ValueError(
            "Say where the photos should go: either a product folder "
            "(reelfactory photos products/my-rack -q \"steel shelf\") or --to some/folder."
        )
    sources = _split(args.source, stock.SOURCES, "photo source")
    keys = {"pexels": args.pexels_key, "pixabay": args.pixabay_key}

    print(f"searching {' + '.join(sources)} for {args.query!r} ({args.orientation})")
    # Over-fetch when filtering, so --sharp still comes back with a full set.
    found = stock.search(
        args.query, count=args.count * (3 if args.sharp else 1),
        sources=sources, orientation=args.orientation, keys=keys,
    )
    if args.sharp:
        found = stock.only_sharp(found)
    found = found[:args.count]
    if not found:
        print("Nothing matched. Try a plainer, more general search term.")
        return 1

    notes = stock.review(found)
    for i, photo in enumerate(found, 1):
        note = notes.get(photo.key)
        print(f"{i:2d}. {photo.size_label:>11}  {photo.source:<8} {photo.credit or '—'}")
        for problem in (note.problems if note else []):
            print(f"      note: {problem}")
    if args.list_only:
        print(f"\n{len(found)} result(s). Drop --list to download them.")
        return 0

    dest = Path(args.to) if args.to else Path(args.product) / "photos"
    saved = stock.download(found, dest, on_progress=_photo_progress)
    if not saved:
        raise StockError("Nothing could be downloaded. Check the internet connection and try again.")

    where = Path(args.to) if args.to else Path(args.product)
    credits = stock.record_credits(where, saved, args.query)
    print(f"\n  {len(saved)} photo(s) saved to {dest}")
    print(f"  where each came from: {credits}")
    if args.product:
        print("  they are added after the photos already there; reorder them with "
              "photo_order in product.yaml, or on the product page in the web UI.")
    return 0


def cmd_import(args) -> int:
    """Preview a catalog, and create its products only with --write."""
    from .storage import catalog as importer
    path = Path(args.file)
    if not path.is_file():
        raise FileNotFoundError(f"No catalog file at {path}")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{path.name} is not UTF-8 text. Save it as 'CSV UTF-8' and try again.") from None
    root = Path(args.products)
    rows = importer.parse_catalog(text, importer.existing_slugs(root))
    bad = [r for r in rows if not r.ok]
    for row in rows:
        if row.ok:
            print(f"  ok    row {row.line:<4} {row.slug:<32} {row.name}")
        else:
            print(f"  !!    row {row.line:<4} {row.slug or '(no slug)':<32} {'; '.join(row.errors)}")
    print()
    print(f"  {len(rows) - len(bad)} valid, {len(bad)} with problems")
    if bad:
        print("  nothing was written. Fix the rows marked !! and run again.", file=sys.stderr)
        return 1
    if not args.write:
        print("  preview only. Add --write to create these products.")
        return 0
    created = importer.write_products(rows, root)
    for spec in created:
        print(f"  created {spec.parent}")
    print()
    print(f"  {len(created)} product(s) created. Add photos to each photos/ folder before building.")
    return 0


def _photo_progress(photo, path, error) -> None:
    if error:
        print(f"   skipped {photo.source} {photo.key}: {error}", file=sys.stderr)
    else:
        print(f"   saved {path.name}  ({photo.size_label}, {photo.source})")


def cmd_plan(args) -> int:
    langs = _split(args.lang, copywriter.LANGS, "language")
    _split(args.aspect, ASPECTS, "aspect ratio")
    slugs = [Path(x).name for x in _expand(args.products)]
    if not slugs:
        raise ValueError("No products found to schedule.")

    days = [d.strip().lower() for d in args.days.split(",") if d.strip()]
    bad = [d for d in days if d not in WEEKDAYS]
    if bad:
        raise ValueError(f"Unknown weekday(s): {', '.join(bad)}. Use mon,tue,wed,thu,fri,sat,sun.")
    wanted = {WEEKDAYS[d] for d in days}
    hour, minute = _parse_clock(args.time)

    day = _parse_start(args.start)
    jobs = [(slug, lang) for _ in range(max(1, args.repeat)) for slug in slugs for lang in langs]
    lines = []
    for slug, lang in jobs:
        while day.weekday() not in wanted:
            day += timedelta(days=1)
        when = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
        lines.append(
            f"- product: {slug}\n"
            f"  lang: {lang}\n"
            f"  aspect: '{args.aspect}'\n"
            f"  platform: {args.platform}\n"
            f"  when: {when:%Y-%m-%d %H:%M}\n"
        )
        day += timedelta(days=1)

    block = "\n".join(lines)
    if args.write:
        dest = Path(args.write)
        header = "" if dest.exists() else "# Posting schedule. Edit freely; status is kept elsewhere.\n\n"
        with open(dest, "a", encoding="utf-8") as fh:
            fh.write(header + block)
        print(f"Added {len(jobs)} entries to {dest}")
        print("Review them, then:  python -m reelfactory queue")
    else:
        print(block, end="")
        print("# Redirect or use --write calendar.yaml to save these.", file=sys.stderr)
    return 0


def cmd_queue(args) -> int:
    entries = cal.load(args.calendar)
    state = cal.State.load(args.state)
    now = datetime.now()
    grace = timedelta(hours=args.grace)
    shown = 0
    tally: dict[str, int] = {}
    print(f"{'when':<22}{'product':<26}{'lang':<6}{'platform':<11}status")
    print("-" * 78)
    for e in entries:
        status = state.status(e)
        if status == "pending":
            if e.when > now:
                marker = "scheduled"
            elif now - e.when > grace:
                marker = "missed"      # 'run' will skip this rather than post it late
            else:
                marker = "due now"
        else:
            marker = status
        tally[marker] = tally.get(marker, 0) + 1
        if not args.all and status != "pending" and e.when < now:
            continue
        print(f"{e.when:%a %d %b %H:%M}     {e.product:<26}{e.lang:<6}{e.platform:<11}{marker}")
        row = state.data.get(e.id, {})
        if row.get("error"):
            print(f"{'':<22}  ! {row['error'].splitlines()[0]}")
        if row.get("url"):
            print(f"{'':<22}  -> {row['url']}")
        shown += 1
    print("-" * 78)
    if not shown:
        print("Nothing pending." + ("" if args.all else "  Use --all to see past posts."))
    else:
        print("  ".join(f"{k}: {v}" for k, v in sorted(tally.items())))
    return 0


def cmd_run(args) -> int:
    args.root = Path(args.brand).resolve().parent
    brand = Brand.load(args.brand)
    entries = cal.load(args.calendar)
    state = cal.State.load(args.state)
    now = cal.parse_when(args.now, "--now") if args.now else datetime.now()
    outroot = Path(args.out)
    products_root = Path(args.products)
    _warn_font({e.lang for e in entries}, brand)

    def build_video(slug: str, lang: str, aspect: str):
        product_dir = products_root / slug
        if not product_dir.exists():
            raise FileNotFoundError(
                f"the calendar refers to product '{slug}' but {product_dir} does not exist"
            )
        prod = Product.load(product_dir)
        return build_one(prod, brand, lang, [aspect], outroot, args)

    runner = Runner(brand, outroot, Path(args.drop), build_video, retries=args.retries)
    print(f"run at {now:%Y-%m-%d %H:%M}  ({len(entries)} entries in the calendar)")

    if args.lookahead > 0:
        runner.prepare(entries, state, now, args.lookahead)
    if args.prepare_only:
        print("   prepare-only, publishing nothing")
        return 0

    ok, bad = runner.run(entries, state, now, args.grace)
    print(f"\n   {ok} published, {bad} failed")
    return 1 if bad else 0


def cmd_serve(args) -> int:
    paths.prepend_bundled_bin()
    ws, brand_path, products_root, out_root = paths.resolve_workspace_paths(
        brand=args.brand, products=args.products, out=args.out,
    )
    paths.activate_workspace(ws)
    try:
        from .web.app import create_app
    except ImportError as exc:
        raise ValueError(
            "The web UI needs Flask. Run:  pip install Flask   (or pip install -r requirements.txt)"
        ) from exc
    app = create_app(
        brand_path=brand_path, products_root=products_root, out_root=out_root
    )
    if args.host in ("0.0.0.0", "::") or os.environ.get("REELFACTORY_ALLOW_LAN") == "1":
        app.config["ALLOW_LAN"] = True
        # The request guard in web.security applies the narrower private LAN
        # rule; disable Flask's earlier static host list for this bind mode.
        app.config["TRUSTED_HOSTS"] = None
    if args.host not in ("0.0.0.0", "::"):
        app.config["TRUSTED_HOSTS"].append(args.host)
    print(f"Reel Factory web UI running at http://{args.host}:{args.port}/  (Ctrl+C to stop)")
    print(f"Error log: {app.config['ERROR_LOG_PATH']}")
    app.run(host=args.host, port=args.port, debug=args.debug)
    return 0


# ---------------------------------------------------------------------- shared


# Core script-building and render helpers live in scripting/service.py and pipeline/build.py.
# Thin imports above keep direct cli.* symbols working cleanly.


def _warn_font(langs, brand: Brand) -> None:
    if "hi" in set(langs) and subtitles.missing_devanagari() and not brand.font_hi:
        print(
            "warning: no Devanagari font found, so Hindi on-screen text will render as boxes.\n"
            "         Install Noto Sans Devanagari (fonts.google.com/noto/specimen/Noto+Sans+Devanagari),\n"
            "         or set font_hi in brand.yaml to a font you do have.",
            file=sys.stderr,
        )


def _parse_start(text: str) -> datetime:
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    low = text.strip().lower()
    if low == "today":
        return today
    if low == "tomorrow":
        return today + timedelta(days=1)
    return cal.parse_when(text, "--start")


def _parse_clock(text: str):
    try:
        hh, mm = text.strip().split(":")
        hour, minute = int(hh), int(mm)
    except ValueError:
        raise ValueError(f"--time should look like 19:00, got {text!r}")
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError(f"--time {text!r} is not a real time of day.")
    return hour, minute


def _split(raw: str, allowed, what: str):
    items = [x.strip() for x in raw.split(",") if x.strip()]
    bad = [x for x in items if x not in allowed]
    if bad:
        raise ValueError(f"Unsupported {what}: {', '.join(bad)}. Choose from {', '.join(allowed)}.")
    if not items:
        raise ValueError(f"No {what} given.")
    return items


def _expand(paths):
    out = []
    for p in paths:
        path = Path(p)
        if path.is_dir() and not (path / "product.yaml").exists():
            kids = sorted(c for c in path.iterdir() if (c / "product.yaml").exists())
            if kids:
                out += kids
                continue
        out.append(path)
    return out


def cmd_desktop(args) -> int:
    from . import desktop
    return desktop.launch(
        workspace=args.workspace,
        brand_path=args.brand,
        products_root=args.products,
        out_root=args.out,
        debug=args.debug,
    )


DISPATCH = {
    "script": cmd_script,
    "photos": cmd_photos,
    "import": cmd_import,
    "build": cmd_build,
    "plan": cmd_plan,
    "queue": cmd_queue,
    "run": cmd_run,
    "serve": cmd_serve,
    "desktop": cmd_desktop,
}
