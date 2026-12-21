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

from . import telemetry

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

from . import ai_script, desktop, paths
from . import calendar as cal
from . import local_script
from . import hosted_script
from .hosted_script import HostedScriptError
from . import script as copywriter
from . import stock
from . import effects, subtitles, templates, voice
from .config import Brand, INTENTS, Product
from .storage import atomic_text, file_lock
from .gemini import GeminiError
from .local_llm import LocalLLMError
from .stock import StockError
from .render import (
    ASPECTS, PRESET_CRF, RenderError, Shot, WHATSAPP_MAX_BYTES, WHATSAPP_WARN_SECONDS,
    end_card as make_end_card, is_video, photo_notes, plan as plan_shots, probe_photos, render,
    whatsapp_size,
)
from .runner import Runner
from .voice import TTSError

ROOT = paths.default_workspace()
TTS_CHOICES = ["edge", "gtts", "gemini", "elevenlabs", "silent"]
SCRIPT_CHOICES = ["template", "ai", "local", "inception"]
PRESETS = list(PRESET_CRF)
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
        return DISPATCH[args.cmd](args)
    except (ValueError, FileNotFoundError, TTSError, RenderError, GeminiError,
            LocalLLMError, HostedScriptError, StockError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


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


def cmd_script(args) -> int:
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
    from . import importer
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


@telemetry.traced('Write script')
def _build_segments(prod: Product, brand: Brand, lang: str, args, variant: int = 0):
    source = getattr(args, "script", "template")
    telemetry.event('Script configuration', writer=source, language=lang, product=prod.slug,
                    photos=len(prod.photos), products=len(prod.collection_members) or 1,
                    explicit_override=bool(prod.script_override(lang)))
    if source not in SCRIPT_CHOICES:
        raise ValueError("Choose an available script writer: template, Gemini, Local model, Inception.")
    intent = getattr(args, "intent", None)
    steer = (getattr(args, "steer", "") or "").strip()
    if intent:
        # Every writer reads the intent off the product, so overriding it here
        # keeps one code path for "what is this video for".
        prod = dataclasses.replace(prod, intent=intent)
    if source == "ai":
        return ai_script.build(
            prod, brand, lang,
            model=brand.gemini_script_model or ai_script.DEFAULT_MODEL,
            api_key=getattr(args, "gemini_key", None),
            backup_key=getattr(args, "gemini_backup_key", None),
            steer=steer,
        )
    if source == "local":
        return local_script.build(
            prod, brand, lang,
            model=getattr(args, "local_model", None) or brand.local_script_model or local_script.DEFAULT_MODEL,
            base_url=getattr(args, "local_url", None) or brand.local_base_url or None,
            api_key=getattr(args, "local_key", None),
            steer=steer,
        )
    if source in hosted_script.PROVIDERS:
        return hosted_script.build(prod, brand, lang, source, steer=steer)
    # The template writer has no model to steer; it picks a fresh hook each
    # time, so asking again is still how you get a different opening line.
    return copywriter.build(prod, brand, lang, variant)


def _build_segment_variants(prod: Product, brand: Brand, lang: str, args, n: int = 3):
    """Up to n different drafts of the same script, for the web UI's
    write-several-and-pick view.

    The template writer is deterministic per product (repeat builds stay
    identical on purpose) so calling it n times would just return n copies of
    the same script; give each variant its own derived seed instead. The AI
    writers already sample at temperature 0.9, so calling them again is
    enough on its own -- except when a product pins an exact script via
    script_override, which is fixed text with nothing to vary.

    Duplicates (a template pool small enough to repeat, or two AI calls that
    happened to land on the same wording) are dropped, so the picker never
    shows two options that read identically -- the list can come back shorter
    than n, but never with a repeat.
    """
    if prod.script_override(lang):
        return [_build_segments(prod, brand, lang, args)]

    source = getattr(args, "script", "template")
    drafts = []
    for i in range(n):
        if source == "template":
            seed = zlib.crc32(f"{prod.slug}-variant-{i}".encode("utf-8"))
            drafts.append(_build_segments(dataclasses.replace(prod, seed=seed), brand, lang, args))
        else:
            drafts.append(_build_segments(prod, brand, lang, args))

    seen, unique = set(), []
    for segs in drafts:
        key = tuple((s.role, s.vo, s.overlay) for s in segs)
        if key not in seen:
            seen.add(key)
            unique.append(segs)
    return unique


def _effective_intent(prod: Product, brand: Brand, args) -> str:
    return getattr(args, "intent", None) or prod.resolve_intent(brand)


def _script_tag(source: str, intent: str = "") -> str:
    writer = {"ai": "Gemini script", "local": "local model script", "inception": "Inception script"}.get(source)
    bits = [b for b in (writer, f"intent: {intent}" if intent else "") if b]
    return f"  ({', '.join(bits)})" if bits else ""


@telemetry.traced('Build reel')
def build_one(prod: Product, brand: Brand, lang: str, aspects, outroot: Path, args,
              segments=None, variant_tag: str = "", photo_names=None, writer: str | None = None):
    """Render every requested aspect ratio of one product in one language.

    Pass `segments` to render an exact script -- the web UI does this when the
    words have been edited by hand, so the render uses what is on screen
    rather than asking the writer for a fresh (and different) draft.

    `photo_names` picks the photo for each line by filename, one per segment,
    instead of cycling through the product's photos in order. The web UI's
    script editor shows a thumbnail per line and sends this, so what you saw
    beside each line is what that line is rendered over.

    `writer` names who drafted `segments` (template/ai/local/inception) for
    the per-video creative record; it defaults to ``args.script``. The
    background queue passes the writer recorded at review time, because by
    then the script is fixed text and ``args.script`` no longer describes it.

    `variant_tag` (e.g. "_v2") is folded into the video filename only, so
    the web UI can build one video per script version someone picked from
    the compare view without each one overwriting the last.

    With --variants N this renders N versions differing only in their opening
    line. The first keeps the usual filename so nothing downstream changes; the
    rest get a _v2, _v3 suffix.
    """
    edited = segments is not None
    if lang not in copywriter.LANGS or not aspects or any(aspect not in ASPECTS for aspect in aspects):
        raise ValueError("Choose a valid language and output shape.")
    telemetry.event('Build configuration', product=prod.slug, language=lang, aspects=','.join(aspects),
                    narration=args.tts, edited_script=edited)
    print(f"\n>> {prod.slug} [{lang}]"
          + ("  (edited script)" if edited else _script_tag(getattr(args, "script", "template"))))
    # Checked before writing a script or paying for TTS: a bad photo would
    # otherwise only surface deep into the render, after that work is done.
    selected_media = _shot_photos(prod, len(segments), photo_names) if edited else prod.default_photos
    if not selected_media:
        raise ValueError("Choose scene media explicitly to include generated AI clips, or add a product photo.")
    sizes = probe_photos([p for p in selected_media if not is_video(p)])
    # Not fatal -- a soft or badly cropped photo still makes a video, and the
    # call on whether that matters is the user's. But it is said here, before
    # the minutes are spent, rather than left to be discovered in the result.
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
        draft = segments if edited else _build_segments(prod, brand, lang, args, v)
        spoken = [s.vo for s in draft]
        if spoken in seen:
            # Nothing to test: a product with a script_ override, or a pool of
            # openings smaller than the number of variants asked for.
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
            from .collections import render_photos
            # Validate before synthesizing audio or starting a render.
            picks = render_photos(prod, draft, photo_names)
        written += _render_variant(
            prod, brand, lang, aspects, outroot, args, tpl, draft, tag,
            photo_names=picks, writer=writer,
        )
    return written


def _describe(prod: Product, tpl, segments) -> None:
    n_clips = sum(1 for p in prod.photos if is_video(p))
    sources = (f"{len(prod.photos) - n_clips} photo(s) + {n_clips} clip(s)"
               if n_clips else f"{len(prod.photos)} photo(s)")
    print(f"   {len(segments)} segments, {sources}, '{tpl.name}' look")
    # The end card takes the last slot, so it is one fewer photo on screen.
    on_screen = len(segments) - (1 if tpl.end_card else 0)
    reused = on_screen - len(prod.photos)
    if reused > 0:
        print(f"   {reused} photo(s) will be shown twice -- add more for more variety")


@telemetry.traced('Render version')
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
        telemetry.event('Narration configuration', backend=args.tts, language=lang, segments=len(segments))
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
        telemetry.event('Narration ready', backend=args.tts, language=lang, clips=len(clips),
                        speech_seconds=round(sum(c.duration for c in clips), 2))
        # Pacing follows the beat, not a fixed metronome: the hook is left
        # hanging, the benefit lines run on. Beat snapping may then adjust those
        # gaps, so the voice track gets the final pauses returned by the plan.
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
        photos = _shot_photos(prod, len(segments), photo_names)
        use_end_card = tpl.end_card and (not prod.collection_members or segments[-1].role == "cta")

        # Word timings only come back from the 'edge' backend; the rest fall
        # back to the static overlay, which Cue does on its own when words==[].
        cues = [subtitles.Cue(s.role, s.overlay, c.words) for s, c in zip(segments, clips)]
        # The money beats are where an accent hit belongs; it lands as the text
        # appears, which is a touch before the line is spoken.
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
                # Subtitles and the end card are laid out at the delivered size.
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
                # The closing line lands on the brand's own card rather than on
                # whichever photo the cycle happened to reach.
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
                    music=None if args.no_music else brand.music,
                    music_volume=brand.music_volume,
                    scrim_color=brand.secondary_color,
                    preset=args.preset,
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
                _write_claims(dest, prod, brand, lang, segments, variant_tag, creative)
            if getattr(args, "preview_results", None) is not None:
                args.preview_results.append({
                    "path": dest, "lang": lang, "aspect": aspect,
                    "scenes": [
                        {"start": timing[2], "photo": photo.name,
                         "end_card": bool(use_end_card and i == len(segments) - 1)}
                        for i, (timing, photo) in enumerate(zip(timings, photos))
                    ],
                })
            telemetry.event('Video saved', aspect=aspect, filename=dest.name)

        # Only the opening line differs between variants, and the caption never
        # quotes it -- one caption serves them all. The web UI may build any
        # picked version by itself, so write the shared caption every time.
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


def _warn(args, message: str) -> None:
    """Print a non-fatal note; the web UI also collects it via ``args.warnings``."""
    print(f"   warning: {message}")
    notes = getattr(args, "warnings", None)
    if isinstance(notes, list) and message not in notes:
        notes.append(message)


def _write_claims(video: Path, prod: Product, brand: Brand, lang: str, segments, variant_tag: str,
                  creative: dict | None = None) -> None:
    """`<video>.claims.json`: what this video's script claimed, checked
    against the product facts (fact_check.py), plus the creative choices it
    was made with (look, writer, language, shape, version, WhatsApp size) so
    Growth can line results up against them. A sidecar, not part of the
    returned file list, and advisory: failing to write it never fails a
    finished render."""
    from . import fact_check
    run = {"lang": lang, "variant_tag": variant_tag, "creative": creative or {},
           "segments": [{"role": s.role, "vo": s.vo, "overlay": s.overlay} for s in segments]}
    try:
        atomic_text(video.with_suffix(".claims.json"), json.dumps(
            fact_check.claims_manifest(prod, brand, [run]), ensure_ascii=False, indent=2))
    except (OSError, TypeError, ValueError) as exc:
        print(f"   note: could not write the claims record ({exc})")


def _shot_photos(prod: Product, count: int, photo_names=None):
    """One photo per line. Without an explicit choice the product's photos
    cycle in order, which is what the CLI has always done; with one, each
    named file is looked up and anything unrecognised (a photo deleted since
    the script was written) quietly falls back to the cycled default."""
    defaults = prod.default_photos
    if not defaults and count:
        by_name = {p.name: p for p in prod.photos}
        if photo_names and len(photo_names) == count and all(name in by_name for name in photo_names):
            return [by_name[name] for name in photo_names]
        raise ValueError("Choose scene media explicitly to include generated AI clips, or add a product photo.")
    fallback = [defaults[i % len(defaults)] for i in range(count)]
    if prod.collection_members:
        from .collections import scene_photos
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


def _free_path(outdir: Path, stem: str, suffix: str) -> Path:
    """`stem.mp4`, or `stem_2.mp4`, `stem_3.mp4`... if that name is taken.

    Rebuilding the same product/language/shape is the normal way to work --
    build it, watch it, change a word, build again. Writing to a fixed name
    made that loop destroy the previous take with no warning, including the
    one you might have preferred. Old files are never touched; deleting them
    is a deliberate act, and the build page has a button for it."""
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
