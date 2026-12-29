# Reel Factory developer guide

This guide explains how Reel Factory works, from the overall shape down to the
functions that do the work. It describes the code as it is today. For
installation and day-to-day use, start with the [README](../README.md).

| Read this | When you want to know |
|---|---|
| **This page** | What the system is, how the layers fit, which module owns what, and where data and secrets live |
| [Workflows](guide/workflows.md) | How each feature runs step by step: products, scripts, rendering, queue, Growth, telemetry, desktop |
| [Reference](guide/reference.md) | Every web route, CLI command and environment flag |
| [Runbook](guide/runbook.md) | How to run each test suite, regenerate diagrams, and add a field, provider or route safely |

**Contents of this page**

1. [System overview](#1-system-overview)
2. [Layers and module map](#2-layers-and-module-map)
3. [Configuration, secrets and data contracts](#3-configuration-secrets-and-data-contracts)
4. [Context: hardest problems, past breakages and ownership](#4-context-hardest-problems-past-breakages-and-ownership)

Paths in this guide are relative to the repository root. A path such as
`pipeline/build.py` is short for `reelfactory/pipeline/build.py`.

---

## 1. System overview

### The idea in one paragraph

A **product** (a folder with facts and photos) and a **brand** (one YAML file)
go in. A **script** comes out as an ordered list of `Segment` objects, one per
scene. Each segment is spoken separately, so its exact length is known. Those
lengths decide how long each photo stays on screen. FFmpeg then draws the
video. Everything else in the repository helps you produce, check, store,
queue or publish that one pipeline's input and output.

```mermaid
flowchart TB
    A["product.yaml, photos/ and brand.yaml"] --> B["Script writer"]
    B --> C["list of Segment (role, vo, overlay)"]
    C --> D["Speech: one clip per segment"]
    D --> E["plan(): shot lengths and caption times"]
    E --> F["FFmpeg pass 1: one moving shot per scene"]
    F --> G["FFmpeg pass 2: transitions, captions, audio mix"]
    G --> H["MP4, caption .txt and .claims.json"]
```

Three rules explain most design choices:

- **The user's words win.** Text you edited or approved is rendered exactly.
  `build_one(segments=...)` never calls a writer again.
- **Time comes from real audio.** Shot lengths and captions are derived from
  measured clip durations, never from a word count.
- **Checks advise, they do not block.** The claim checker flags "₹999" when the
  product says ₹1,499, but the user decides. Only broken structure or an
  explicit `must_say` / `avoid` rule can reject an AI draft.

### What stays local and what leaves the machine

Rendering, storage and claim checking are always local. A service is contacted
only when a feature that needs it is used.

| Feature | Local | External | What is sent |
|---|---|---|---|
| Template script | Yes | None | Nothing |
| Gemini / Inception script | | Google / Inception | The prompt: product and brand facts, plus fresh photo descriptions |
| Local model script | Yes, if the server URL is local | The configured server | The same prompt |
| Photo analysis | | Google Gemini | Still images and a short product brief, only after **Analyze photos** |
| Speech: `edge`, `gtts`, `gemini`, `elevenlabs` | | The chosen provider | The spoken lines |
| Speech: `silent` | Yes | None | Nothing |
| Stock photos | | Pexels, Pixabay | The search words |
| ElevenLabs AI clip | | ElevenLabs | The prompt and, by default, a reference frame |
| Gemini image import | Yes, FFmpeg animates it | None from the app | You make the image yourself in Gemini Apps |
| Growth research | | Google News RSS, or Tavily | The search words |
| Growth publishing | | Postiz | The finished video, caption and schedule |
| Langfuse export | | Your configured server | Allowlisted metadata, off by default |

> The default voice is `edge`, so a default build needs internet access even
> with the offline template writer. Use `--tts silent` for a fully offline build.

### Three ways in, one application

| Interface | Start it | Entry point | How it reaches the core |
|---|---|---|---|
| Browser UI | `python -m reelfactory serve` | `cli.cmd_serve` → `web.app.create_app` | Flask on `http://127.0.0.1:5000/` |
| Desktop window | `python -m reelfactory desktop` | `cli.cmd_desktop` → `desktop.launch` | The same Flask app on a random loopback port, shown by PyWebView |
| Command line | `python -m reelfactory build …` | `cli.main` | Calls the packages directly |

The desktop window is not a second UI: it runs the browser UI in a native
window. In the packaged executable, starting with no arguments means `desktop`
(`reelfactory/__main__.py`).

```mermaid
flowchart TB
    subgraph Entry["Entry points"]
        Browser["Browser UI (web/)"]
        Desktop["Desktop window (desktop.py)"]
        CLI["Command line (cli.py)"]
    end
    subgraph Features["Feature packages"]
        Jobs["jobs/: render queue, calendar"]
        Flows["workflows/: Script Graph A, reviews, Growth Graph B"]
        Growth["growth/: briefs, posts, insights"]
        Pipe["pipeline/: build and render"]
        Script["scripting/: writers and prompt brief"]
    end
    Prov["providers/: HTTP clients, speech, photos, clips"]
    Support["runtime/, storage/, observability/"]
    Domain["domain/: models and rules"]
    Files[("YAML, media, SQLite, .env")]
    Cloud["External services (opt-in)"]
    FF["FFmpeg and ffprobe"]

    Desktop --> Browser
    Browser --> Jobs
    Browser --> Flows
    Browser --> Growth
    CLI --> Jobs
    CLI --> Pipe
    Jobs --> Pipe
    Flows --> Script
    Pipe --> Script
    Script --> Prov
    Growth --> Prov
    Prov --> Support
    Support --> Domain
    Prov --> Cloud
    Pipe --> FF
    Support --> Files
```

For the full boundary diagram, open
[hld-system.svg](architecture/hld-system.svg)
([Mermaid source](architecture/hld-system.mmd)). Related detail diagrams:
[modules](architecture/lld-modules.svg),
[data contracts](architecture/lld-data-contracts.svg),
[request sequence](architecture/lld-request-sequence.svg) and
[photo context](architecture/lld-photo-context.svg).

### How the pieces are wired together

Lower layers sometimes need something from a higher layer. For example,
`scripting/brief.py` may run the LangGraph workflow in `workflows/`. Importing
upwards would break the layering, so the package uses two small files:

- **`reelfactory/_bindings.py`** declares empty slots (ports) and imports
  nothing from the application.
- **`reelfactory/_composition.py`** fills the slots. `configure()` runs once,
  from `reelfactory/__init__.py`, whenever the package is imported.

| Slot in `_bindings` | Filled with | Used by |
|---|---|---|
| `activate_workspace` | Points the Gemini, local-model, stock and look modules at one workspace | `runtime/paths.py` |
| `script_writer` | Loads Script Graph A on demand through `workflows.load_script_writer` | `scripting/brief.py` |
| `preflight_dependencies` | The provider modules the readiness checks inspect | `runtime/preflight.py` |
| `langfuse_config` | `runtime.settings.langfuse_config` | `observability/langfuse_sink.py` |
| `inception_writer` | `scripting.inception_script.build` | `providers/llm/inception.py` |

The imports inside these functions are deliberately lazy. Importing the CLI must
not load Flask, PyWebView or LangGraph, and
`test_importing_cli_does_not_load_web_or_desktop_frameworks` enforces that.

### Why there are small files at the top level

`reelfactory/gemini.py`, `reelfactory/config.py`, `reelfactory/render.py` and
about 30 others contain three lines each:

```python
import sys
from .pipeline import render as _module
sys.modules[__name__] = _module
```

These **compatibility aliases** remain from before the code moved into
subpackages. They keep old imports working, and because the alias *is* the
canonical module, patching `reelfactory.render` in a test patches
`reelfactory.pipeline.render` too. Write new code against the canonical path.
Some names changed in the move:

| Alias | Canonical module |
|---|---|
| `reelfactory.config` | `domain/models.py` |
| `reelfactory.templates` | `domain/looks.py` |
| `reelfactory.collections` | `domain/product_sets.py` |
| `reelfactory.script` | `scripting/template_writer.py` |
| `reelfactory.ad_prompt` | `scripting/brief.py` |
| `reelfactory.hosted_script` | `providers/llm/inception.py` |
| `reelfactory.local_llm` | `providers/llm/local.py` |
| `reelfactory.importer` | `storage/catalog.py` |
| `reelfactory.calendar` | `jobs/calendar_queue.py` |

> Never run Python with `reelfactory/` itself as the working directory.
> `collections.py` and `calendar.py` would hide the standard library modules of
> the same name, and imports would fail far from the cause.

---

## 2. Layers and module map

### The dependency rule

Code may import from its own layer or from layers below it, never above.
Packages on the same feature level (`jobs`, `workflows`, `growth`) may not
import each other.

```mermaid
flowchart TB
    cli["cli.py"] --> desktop["desktop.py"] --> web["web/"]
    web --> features["jobs/ | workflows/ | growth/ (siblings, no imports between them)"]
    features --> pipeline["pipeline/"] --> scripting["scripting/"] --> providers["providers/"]
    providers --> support["runtime/ | storage/ | observability/ (siblings)"]
    support --> domain["domain/ (imports no other layer)"]
```

A layer may also skip levels downwards: `web/` can import `domain/` directly.

[`tests/test_architecture_layers.py`](../tests/test_architecture_layers.py)
enforces this by parsing every import, including those inside functions:

| Test | Protects |
|---|---|
| `test_canonical_imports_only_point_downward` | The allowed layers (`_ALLOWED`) and the third-party packages each layer may use (`_EXTERNAL`) |
| `test_legacy_modules_are_silent_aliases` | Each alias stays exactly three lines |
| `test_relocated_aliases_share_module_state` | An alias and its target are the same module object |
| `test_desktop_packaging_asset_directories_stay_in_place` | `web/templates/` and `web/static/` stay where the packager expects them |
| `test_importing_cli_does_not_load_web_or_desktop_frameworks` | CLI start-up stays light |
| `test_typed_writer_and_render_options_preserve_defaults` | The default writer, voice and preset |

### Module map

"Called by" lists the main importers, not every one.

#### `domain/`: models and rules, no network

| Module | Owns | Called by |
|---|---|---|
| `domain/models.py` | `Brand`, `Product`, YAML reading/writing, intents, photo ordering, `PROMPT_REVISION` | Almost everything |
| `domain/script_rules.py` | `Segment`, the scene plan, response parsing, shape and guardrail checks | `scripting/`, `observability/evals.py` |
| `domain/fact_check.py` | The deterministic claim check, claims manifest and creative-tag cleaning | `scripting/service.py`, `pipeline/build.py`, `jobs/render_jobs.py`, `workflows/`, `growth/`, `web/` |
| `domain/photo_context.py` | Photo-analysis file format and the freshness rule | `providers/vision/photo_analysis.py`, `domain/product_sets.py` |
| `domain/product_sets.py` | Collections: member snapshots and picture-to-product matching | `pipeline/build.py`, `scripting/`, `jobs/`, `web/` |
| `domain/looks.py` | `Template`, loaded from `templates/*.yaml` | `pipeline/`, `jobs/`, `cli.py`, `web/` |
| `domain/effects.py` | Optional light effects, drawn as an ASS file | `domain/looks.py`, `pipeline/render.py` |
| `domain/media_rules.py` | Output shapes, sharpness/crop limits, `photo_notes`, `RenderError` | `pipeline/`, `providers/stock/`, `web/` |
| `domain/dotenv.py` | Parsing of `.env` lines | `runtime/settings.py`, `observability/redaction.py` |
| `domain/_atomic.py` | `atomic_text`: write a temporary file, then replace | `domain/models.py`, `storage/files.py` |

#### `runtime/`, `storage/`, `observability/`: support

| Module | Owns | Called by |
|---|---|---|
| `runtime/paths.py` | Bundle and workspace locations, first-run seeding, bundled FFmpeg on PATH | `cli.py`, `desktop.py`, providers |
| `runtime/settings.py` | Environment and `.env` precedence, Langfuse configuration | Providers, `growth/posts.py`, `web/api_settings.py` |
| `runtime/preflight.py` | The dashboard's readiness checks | `web/routes_brand.py` |
| `storage/files.py` | `file_lock` (threads and processes) and `atomic_text`; re-exported as `storage` | `web/`, `jobs/`, `pipeline/build.py`, `workflows/script_runs.py` |
| `storage/records.py` | `Store`, a small SQLite record store, plus `digest` and `now` | `growth/store.py`, `jobs/render_jobs.py`, `web/ai_video.py`, `workflows/growth_graph.py` |
| `storage/catalog.py` | CSV/TSV product import | `cli.py`, `web/routes_products.py` |
| `observability/telemetry.py` | Events, spans, generations, scores and trace IDs | All working layers |
| `observability/redaction.py` | Removal of secrets, URLs, paths and contact details | `web/diagnostics.py`, `observability/`, `workflows/script_runs.py` |
| `observability/evals.py` | Deterministic script scores | `scripting/service.py`, `workflows/script_graph.py`, tests |
| `observability/langfuse_sink.py` | The opt-in metadata exporter | `observability/telemetry.py`, `cli.py`, `desktop.py` |

#### `providers/`: adapters for services and FFmpeg clip tools

| Module | Owns | Called by |
|---|---|---|
| `providers/llm/base.py` | The `LLMClient` port, `LLMRequest`, `LLMResult`, `Usage` | Text clients, `scripting/` |
| `providers/llm/gemini.py` | Gemini HTTP calls, retries, backup key | `scripting/ai_script.py`, speech, vision, `web/growth.py` |
| `providers/llm/local.py` | OpenAI-compatible local servers | `scripting/local_script.py`, `web/growth.py` |
| `providers/llm/inception.py` | Inception HTTP calls | `scripting/inception_script.py`, `web/growth.py` |
| `providers/llm/langchain_adapter.py` | Turns off LangSmith tracing; `ReelChatModel` bridge | `workflows/script_graph.py`, `workflows/growth_graph.py` |
| `providers/tts/voice.py` | All speech backends, clip measurement, joining | `pipeline/build.py`, `web/routes_scripts.py` |
| `providers/tts/elevenlabs.py` | ElevenLabs speech and key list | `providers/tts/voice.py`, `providers/video/ai_video.py` |
| `providers/vision/photo_analysis.py` | Gemini photo descriptions, cache and snapshots | `web/routes_products.py`, `scripting/brief.py` |
| `providers/stock/stock.py` | Pexels/Pixabay search, safe download, credits | `cli.py`, `web/routes_stock.py`, `web/routes_products.py` |
| `providers/video/ai_video.py` | ElevenLabs clips and local image animation | `web/ai_video.py` |
| `providers/video/frame_editor.py` | Reading and replacing single frames | `web/frame_editor.py` |
| `providers/research/research.py` | Google News RSS and Tavily search | `web/growth.py`, `workflows/growth_graph.py` |
| `providers/social/social.py` | The Postiz client, `safe_url`, metric parsing | `growth/posts.py`, `web/growth.py` |

#### `scripting/` and `pipeline/`: the core

| Module | Owns | Called by |
|---|---|---|
| `scripting/service.py` | Writer choice: `build_segments`, `build_segment_variants`, `rewrite_scene`; `ScriptDraft` | `cli.py`, `pipeline/build.py`, `web/` |
| `scripting/brief.py` | The shared prompt, validation retries, Hindi edit, single-line rewrite | The three AI writers, `workflows/script_graph.py` |
| `scripting/template_writer.py` | The offline writer, alternate lines, post caption | `scripting/service.py`, `pipeline/build.py`, `web/` |
| `scripting/ai_script.py` | The Gemini writer | `scripting/service.py` |
| `scripting/local_script.py` | The local-model writer, with named scene slots | `scripting/service.py` |
| `scripting/inception_script.py` | The Inception writer, English only | `scripting/service.py` |
| `pipeline/options.py` | `WriterOptions`, `RenderOptions` | `web/`, `jobs/render_jobs.py` |
| `pipeline/build.py` | `build_one`: the whole build for one product and language | `cli.py`, `jobs/render_jobs.py`, `web/routes_builds.py` |
| `pipeline/render.py` | `plan`, `render` and every FFmpeg render command | `pipeline/build.py`, upload checks in `web/` |
| `pipeline/subtitles.py` | On-screen text (ASS) and font detection | `pipeline/build.py`, `runtime/preflight.py` (through the binding) |

#### `workflows/`, `jobs/`, `growth/`: features built on the core

| Module | Owns | Called by |
|---|---|---|
| `workflows/script_graph.py` | Script Graph A: one bounded AI draft | `scripting/brief.py` (through the binding) |
| `workflows/script_runs.py` | Background drafts and saved reviews | `web/app.py`, `web/routes_scripts.py` |
| `workflows/growth_graph.py` | Growth Graph B: angle suggestions, idempotent brief saving | `web/growth.py` |
| `jobs/render_jobs.py` | `RenderQueue`: snapshots and the background worker | `web/render_jobs.py` |
| `jobs/calendar_queue.py` | `calendar.yaml` entries and their saved status | `cli.py`, `jobs/runner.py` |
| `jobs/runner.py` | Pre-render and publish whatever is due | `cli.cmd_run` |
| `jobs/publish.py` | `dryrun` and `folder` publishers, and stubs for the rest | `jobs/runner.py` |
| `growth/briefs.py` | Output selection and creative tags | `growth/posts.py`, `growth/insights.py`, `web/growth.py` |
| `growth/posts.py` | The publishing state machine | `web/growth.py` |
| `growth/insights.py` | Descriptive comparison of published posts | `web/growth.py` |
| `growth/store.py` | Re-exports `storage/records.py` for Growth | `growth/__init__.py` |

#### `web/`: the Flask UI

| Module | Owns |
|---|---|
| `web/app.py` | `create_app`: builds the app, the shared route context, and registers everything |
| `web/helpers.py` | Form parsing, safe folder lookup, saved scripts, uploads, sample cache |
| `web/routes_brand.py` | Dashboard, brand form, repair of broken YAML, the 404 page |
| `web/routes_products.py` | Products, uploads, photo analysis, import, collections |
| `web/routes_stock.py` | Stock photo finder |
| `web/routes_scripts.py` | Script editor, versions, reviews, line rewrite, listen, fact check |
| `web/routes_builds.py` | Build, queue, preview, output files |
| `web/render_jobs.py` | Queue page, presets, recipe download and reopen |
| `web/growth.py` | Growth workspace |
| `web/ai_video.py`, `web/frame_editor.py` | Scene clip generation and frame edits |
| `web/api_settings.py` | API keys and model names |
| `web/security.py` | Host, origin and CSRF checks |
| `web/diagnostics.py`, `web/debugger.py` | Request IDs, the redacted log, the `/debug` viewer |
| `web/preview_cache.py` | Bounded storage for draft previews |

Pages are plain Jinja (`web/templates/`) with progressive JavaScript
(`web/static/`). The main forms work without JavaScript. Extras such as
**Listen**, live fact-check refresh, the media picker and the frame editor
need it.

#### Entry points

| Module | Owns |
|---|---|
| `cli.py` | Argument parsing and the nine commands in `DISPATCH` |
| `desktop.py` | The embedded server and PyWebView window |
| `__main__.py` | `python -m reelfactory` |

---

## 3. Configuration, secrets and data contracts

### Core types

```mermaid
classDiagram
    class Product {
        slug, dir, photos
        facts, copy and rules
        load(product_dir)
        check_fields(data, where)
    }
    class Brand {
        identity, contact, voice, models
        load(path)
    }
    class Segment {
        role: str
        vo: str
        overlay: str
    }
    class ScriptDraft {
        trace_id
    }
    class WriterOptions {
        script, intent, steer, keys, root
    }
    class RenderOptions {
        tts, preset, template, whatsapp_safe
    }
    Product ..> Segment : facts
    Brand ..> Segment : facts
    WriterOptions ..> ScriptDraft : choose writer
    ScriptDraft "1" o-- "1..*" Segment
    RenderOptions ..> Segment : how to render
```

| Type | Defined in | What to know |
|---|---|---|
| `Brand` | `domain/models.py` | Loaded with `Brand.load(path)`. A missing `logo` or `music` file is an error. Never holds an API key. |
| `Product` | `domain/models.py` | Loaded with `Product.load(folder)`. Needs `name_en`, `name_hi` and at least one photo or clip. |
| `Segment` | `domain/script_rules.py` | One scene. `vo` is spoken, `overlay` is shown, and `role` picks the caption style and the pause after it. |
| `ScriptDraft` | `scripting/service.py` | A `list` of segments that also carries `trace_id`, linking a video back to the draft it came from. |
| `WriterOptions` | `pipeline/options.py` | What a script writer may be told. `from_args()` adapts CLI arguments. |
| `RenderOptions` | `pipeline/options.py` | What `build_one` reads: voice, preset, look, effects, music, WhatsApp mode, and callbacks used by the queue. |

`Brand.load` and `Product.load` **reject unknown keys** with `ValueError`. A
typo is reported instead of being silently ignored, and a new setting has to
be a declared dataclass field. A YAML syntax error is also turned into a
`ValueError` with its line and column, which the web UI shows on a repair page.

Roles are `hook`, `reveal`, `offer`, `usp`, `proof`, `price`, `urgency` and
`cta` (`ALL_ROLES`), plus `custom` for hand-added or pinned lines.

### Files in a workspace

The **workspace** is the folder that holds `brand.yaml`. When you run from
source it is the repository root unless you choose another.

| File or folder | Written by | Contents | In Git? |
|---|---|---|---|
| `brand.yaml` | You, Brand page, API settings (model names) | One client's identity, contact details, voices and look | No |
| `brand.example.yaml` | Maintainers | Blank template that seeds a new desktop workspace | Yes |
| `.env` | You, API settings | API keys and provider URLs | No |
| `.env.example` | Maintainers | Lists common keys, without values | Yes |
| `products/<slug>/product.yaml` | You, product form, importer | Facts, copy, intent, rules, photo order | No |
| `products/<slug>/photos/` | Uploads, stock finder, clip tools | Stills and clips | No |
| `products/<slug>/photo_analysis.yaml` | Photo analysis | Descriptions with a SHA-256 per photo | No |
| `products/<slug>/saved_photo_summaries.yaml` | Product page | Named analysis snapshots | No |
| `products/<slug>/photo_credits.yaml` | Stock finder | Source of each stock photo | No |
| `products/<slug>/saved_scripts.yaml` | Script editor | Named scripts per language, with photos | No |
| `products/<slug>/collection.yaml` | Collection creation | Slugs the collection was built from | No |
| `templates/*.yaml` | Maintainers or you | Visual looks | Yes |
| `out/<slug>/` | Builds | Videos, captions and sidecars | No |
| `calendar.yaml`, `out/queue_state.json` | You / `run` | Optional schedule and its status | No |
| `logs/reelfactory.log` | Web UI | Rotating, redacted log (2 MB, 5 backups) | No |

Extra per-product data lives in its own file because `Product.load` rejects
unknown keys, and because a saved script is not a product fact.

### `product.yaml` at a glance

```yaml
name_en: Steel Rack          # required
name_hi: स्टील रैक             # required
price: "₹4,499"
usp_en: [Holds 150 kg per shelf, Rust-resistant coating]
usp_hi: [हर शेल्फ पर 150 किलो, ज़ंग-रोधी कोटिंग]
intent: offer                # sell | offer | launch | awareness | footfall | enquiry | restock | educate | festival
offer: Free delivery this week
specs: {Shelves: 5}          # any label and value
must_say: [Made in Kanpur]   # AI writers must speak this
avoid: [cheapest]            # must never appear
target_seconds: 35
photo_order: [2.jpg, 1.jpg]  # unlisted photos follow in natural order
# script_en / script_hi pin exact lines and skip every writer
```

Hindi output prefers the `_hi` version of a field and falls back to the plain
one (`Product.spec`, `Product.lines`). `usp_en` and `usp_hi` do not fall back:
each language needs its own selling points unless its script is pinned.

Several choices resolve in order: product, then brand, then a built-in default.
For intent, a collection with no intent of its own uses `awareness` before the
brand default (`Product.resolve_intent`).

### `.env` parsing and precedence

`domain/dotenv.py` parses the file. Names are case-insensitive, one pair of
surrounding quotes is removed, and lines starting with `#` are ignored.
`runtime/settings.py` reads the file **without copying it into the process
environment**. That matters for the flags below.

| Setting | Order, first match wins |
|---|---|
| Gemini, ElevenLabs, stock and local-model keys | CLI flag or argument where one exists → environment variable → first non-empty alias in `.env` |
| Inception key, model and URL | Environment variable → `.env` → built-in default for model and URL |
| Local model URL | `--local-url` → `local_base_url` in `brand.yaml` → `LOCAL_LLM_BASE_URL` → `.env` → `http://localhost:11434/v1` |
| Postiz, Tavily and Langfuse settings | Environment variable, **even if empty** → **last** matching entry in `.env`, so a later blank clears it |

`brand.yaml` always has a non-empty `local_base_url` unless you blank it, so
the `LOCAL_LLM_BASE_URL` variable takes effect only when that value is blank.

> **Some flags are read only from the real process environment.**
> `REELFACTORY_SCRIPT_GRAPH`, `REELFACTORY_ALLOW_LAN`, `REELFACTORY_SECRET_KEY`
> and `REELFACTORY_WORKSPACE` have no effect inside `.env`. The
> `REELFACTORY_LANGFUSE*` flags work in either place. See the
> [flag table](guide/reference.md#environment-variables).

`serve` and `desktop` activate the workspace that holds the chosen `brand.yaml`,
so every provider reads that folder's `.env`. The other CLI commands pass that
folder to the script writers, but speech and stock photos read the *default*
workspace. If you use `--brand` with another folder on the CLI, set those keys
as environment variables, or set `REELFACTORY_WORKSPACE`.

### SQLite databases

| File | Owner | Holds |
|---|---|---|
| `render_jobs/workspace.sqlite3` | `jobs/render_jobs.py` | `render` jobs and `preset` records. Media snapshots sit beside it in `render_jobs/snapshots/<id>/`. |
| `growth/workspace.sqlite3` | `growth/store.py` | `research`, `brief`, `accounts`, `post` and metric `snapshot` records |
| `ai_video/workspace.sqlite3` | `web/ai_video.py` | `clip` jobs |
| `workflows/checkpoints.sqlite3` | `workflows/script_runs.py` | A `script_runs` table plus LangGraph checkpoints, kept for 14 days |

The first three use the same `Store` class: one `records` table with `id`,
`kind` and JSON `data`. `Store.update()` takes the write lock first and accepts
`states=` and `expected_revision=`, so two requests cannot both move a record
out of the same state.

### Files beside a finished video

For `out/my-rack/my-rack_hi_v2_9x16_wa.mp4`, the name means product, language,
version 2, shape and WhatsApp-ready. Optional parts are left out when unused.
A name already taken gets `_2`, `_3` and so on, so a rebuild never overwrites
an earlier video.

| File | Made by | Purpose |
|---|---|---|
| `<slug>_<lang>_caption.txt` | Every build | Text to paste into the post. One per language, replaced on each build. |
| `<video>.claims.json` | Every non-preview build | What the script claimed and which facts support it |
| `<video>.recipe.json` | Queued builds only | The exact reviewed inputs |

An abridged `.claims.json`:

```json
{
  "schema": 1,
  "checked_at": "2026-01-01T10:00:00+00:00",
  "product": "my-rack",
  "facts": {"name_en": "Steel Rack", "price": "₹4,499"},
  "runs": [{
    "lang": "en",
    "variant_tag": "",
    "creative": {"template": "bold", "writer": "ai", "lang": "en",
                 "aspect": "9:16", "variant_tag": "", "whatsapp_safe": false},
    "claims": ["₹4,499"],
    "issues": [],
    "summary": {"ungrounded": 0, "avoid": 0, "must_say": 0, "total": 0}
  }],
  "advisory": true,
  "trace_id": "0123456789abcdef0123456789abcdef"
}
```

It never contains voice, model, URL or key settings. Growth reads `creative` to
compare looks and writers, and `trace_id` to link results to telemetry. A
failure to write this file does not fail the render.

---

## 4. Context: hardest problems, past breakages and ownership

**What was the hardest thing to get right in the videos?**
Keeping every photo, subtitle, background beat, and Hindi voiceover timed smoothly together—without jerky zooms, washed-out colours, or broken Hindi lettering—took careful tuning.
On the writing side, the trickiest part was stopping AI models from inventing fake prices or discounts while keeping each line short enough for fast reels.

**What broke, and how did you fix it?**
Commit history records concrete failures across four areas and how each was fixed:

- **Hung FFmpeg runs, late photo errors & misleading quality presets (`6c0cdb5`, `8bdbb63`):** `ffmpeg`/`ffprobe` subprocesses had no timeouts (allowing bad inputs to hang renders indefinitely), corrupt photos were only caught *after* TTS had already run, and quality settings did not match actual output. Fixed with bounded timeouts, upfront `ffprobe` photo validation before script/TTS work, and calibrated quality presets.
- **Windows desktop launch, packaging, fonts & stale restart ports (`273aa58`, `0e24b61`, `d0ee081`):** Desktop launch, PyInstaller packaging, Windows font detection, and Windows restarts hit failures—including `start_windows.bat` polling stale leftover servers on busy ports (`5000` / Ollama). Fixed desktop launch/packaging and font detection, and added `:free_port` cleanup plus interactive-safe wait loops before startup.
- **Silently failing Build and Load/Delete buttons (`dd8f553`, `cc1a890`):** The build form had no explicit `action=` attribute (so after `script/pick`, clicking **Build** re-submitted to `script/pick` and silently did nothing), and disabling submit buttons synchronously inside the `submit` handler dropped the clicked button's `name=value` pair from **Load**/**Delete** POST bodies. Fixed by setting an explicit `action=".../build"` and deferring button disable via `setTimeout`.
- **Hidden results, duplicate queue clicks, off-screen buttons & click-through video cards (`c2db0b5`, `b4c6a06`, `3a096c0`):** Page scroll restoration hid errors, finished videos, and `"Added to the background render queue"` notices above the fold (causing double clicks and duplicate jobs), **Build**/**Queue** sat below the fold on `1366x768` screens, video thumbnails painted black, and wrapping finished-video cards in `<label>` made pressing Play tick **Delete**. Fixed by scrolling to alerts/`data-scroll-result`, moving Build/Queue into the Review bar, adding `#t=0.5` frame previews, and removing the `<label>` card wrapper.
- **Lost drafts, apostrophe crashes & overlapping prompts (`d194ff3`, `655dfed`, `4bac77d`, `c1c113f`):** Failed saves/generations wiped unfinished scenes or other generated languages, apostrophes in script names broke delete confirmations, cached back-navigation left forms frozen, and draft prompts overlapped. Fixed with atomic saves, draft/language preservation on errors, page/control restoration, and serialized updates.
- **Capped ~40s reels, undershooting small models, dropped Hindi scenes & ignored guardrails (`08acbd3`, `a7fd761`, `1f3588a`, `63c1f33`, `6c0cdb5`):** A hardcoded `6-16` word range per line capped videos around 40s regardless of `target_seconds`, smaller local models undershot length or invented extra scenes, Hindi edits dropped required scenes, and `must_say`/`avoid` rules were prompt-only without checks. Fixed with dynamic word budgets, fixed scene slots, length/Hindi recovery retries, and post-generation guardrail verification.
- **Stuck background reviews, corrupt checkpoints, Growth numeric gaps & over-redaction (`5c3ca3c`, `201f515`):** Dead worker processes left `script_runs` drafts stuck as `"running"`, draft model calls held workspace file/DB locks, corrupt `checkpoints.sqlite3` files broke startup, Growth failed to flag unsupported numbers in angles or keep initial angles when revision failed, a JS syntax error disabled desktop link clicks, API connection tests used wrong URLs/key aliases, and short `.env` secrets (<4 chars) redacted normal numbers like prices. Fixed with OS-locked worker leases, lock-free model calls, corrupt-DB tolerance, Growth numeric/escaping critique with fallback retention, API test/desktop script fixes, and a 4-char minimum for secret redaction.
- **Security, upload validation, concurrency, cache & queue management (`b8167a4`, `72b2e60`, `90974bd`):** Hardened path/file access, upload validation, concurrent build/collection media ownership, media cache invalidation, calendar parsing, credential exposure in request errors, and atomic queued/failed job deletion (`POST /renders/<id>/delete`).

**What did the owner decide, and what did the AI agents do?**
You set every product, privacy, and cost boundary: keeping the app local (desktop window and browser), keeping local models, keeping brand info out of Git, limiting telemetry to opt-in metadata, only auto-fixing numbers in newly generated AI scripts, and prioritizing single-line rewrites (`#13`) and this guide.
The AI agents (`Antigravity`, `Claude`, `Codex`) audited the codebase, split it into clean layered modules, built the script workflows, single-line rewrites, and tracking hooks, caught bugs through code reviews, and wrote the diagrams and docs.

---

Next: [how every workflow runs, step by step](guide/workflows.md).
