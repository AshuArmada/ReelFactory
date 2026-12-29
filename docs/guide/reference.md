# Routes, commands and flags

Part of the [developer guide](../GUIDE.md).

1. [Web routes](#web-routes)
2. [Command line](#command-line)
3. [Environment variables](#environment-variables)

---

## Web routes

`web/app.create_app` registers 81 application routes plus Flask's static files.
All of them are for the local UI. There is no public API and no login.

**Every request** passes the checks in `web/security.py`:

- The host must be `localhost`, `127.0.0.1` or `[::1]`. Private LAN addresses
  work only when LAN access is on.
- A request that changes something must come from the same origin and carry the
  session's CSRF token, as the form field `_csrf_token` or the header
  `X-CSRF-Token`.
- A request body may be at most 256 MB.

In the tables, **P** means `/products/<slug>`. A slug that is not in its plain,
canonical form gets a 404.

### `web/routes_brand.py`

| Method | Route | Purpose |
|---|---|---|
| GET | `/` | Dashboard: products, problems and readiness checks |
| GET, POST | `/brand` | Show and save brand settings |
| POST | `/brand/repair` | Save corrected raw `brand.yaml` |
| GET | `/brand/asset/<key>` | The uploaded logo or music file |

### `web/routes_products.py`

| Method | Route | Purpose |
|---|---|---|
| GET, POST | `/products/new` | Create a product |
| GET, POST | `P/edit` | Edit facts, upload, reorder and delete photos |
| POST | `P/repair` | Save corrected raw `product.yaml` |
| POST | `P/duplicate` | Copy the whole product folder |
| POST | `P/delete` | Delete a product; the slug must be typed to confirm |
| GET | `P/photos/<filename>` | One photo or clip |
| POST | `P/scenes/media` | Upload media from the scene editor (JSON reply) |
| POST | `P/photos/analyze` | Describe photos with Gemini |
| POST | `P/photos/summary` | Edit the combined summary |
| POST | `P/photos/summary/archive`, `…/restore`, `…/delete` | Named summary snapshots |
| GET, POST | `/products/import` | Catalog form and preview |
| POST | `/products/import/create` | Create the previewed products |
| POST | `/collections/new` | Choose photos, then create a collection |

### `web/routes_stock.py`

| Method | Route | Purpose |
|---|---|---|
| GET, POST | `P/photos/stock` | Search form and results |
| POST | `P/photos/stock/add` | Download the ticked photos |

### `web/routes_scripts.py`

| Method | Route | Purpose |
|---|---|---|
| GET | `P/build` | The script and build editor |
| POST | `P/script` | Write or rewrite a whole draft |
| POST | `P/script/variants` | Write several versions to compare |
| POST | `P/script/pick` | Use the chosen version or versions |
| POST | `P/script/compare` | Go back to the comparison with edits kept |
| POST | `P/script/rewrite-line` | Rewrite one scene (JSON or form) |
| POST | `P/script/hooks` | Suggest opening lines (JSON) |
| POST | `P/script/save`, `…/load`, `…/clear` | Saved-script library and working draft |
| POST | `P/script/saved/delete`, `P/script/saved/clear` | Remove one saved script, or all |
| POST | `P/fact-check` | Check the claims in one language's draft (JSON) |
| POST | `P/tts-sample` | Listen to one line (audio) |
| POST | `/brand/voice-sample` | Make a sample of a brand voice |
| GET | `/brand/voice-sample/<filename>` | Play that sample |
| GET | `/script-runs/<key>` | Background draft review; needs Script Graph A |

### `web/routes_builds.py`

| Method | Route | Purpose |
|---|---|---|
| POST | `P/build` | Render now, inside the request |
| POST | `P/queue` | Queue the reviewed draft |
| POST | `/products/batch-queue` | Write and queue scripts for several products (JSON) |
| POST | `P/preview` | Render a small draft (JSON with scene times) |
| POST | `P/preview/clear` | Remove finished previews |
| POST | `P/build/delete` | Delete chosen output files |
| GET | `/out/<slug>/<filename>` | Play or download an output file |
| POST | `/outputs/reveal` | Show a file in the system file manager |

### `web/render_jobs.py`

| Method | Route | Purpose |
|---|---|---|
| GET | `/renders` | Queue page |
| GET | `/renders/status` | Jobs as JSON |
| POST | `/renders/start` | Start waiting jobs |
| POST | `/renders/<id>/<action>` | `cancel`, `stop`, `retry`, `repeat` or `delete` |
| GET | `/renders/<id>/recipe` | Download the recipe |
| GET | `/renders/<id>/reopen` | Open the recipe in the editor |
| GET, POST | `/renders/presets` | List and save render presets |
| GET | `/renders/presets/<id>` | Export a preset |
| POST | `/renders/presets/<id>/delete` | Delete a preset |

### `web/growth.py`

| Method | Route | Purpose |
|---|---|---|
| GET | `/growth` | Growth workspace |
| POST | `/growth/research` | Search news or the web |
| POST | `/growth/suggest` | Suggest angles (Graph B) |
| POST | `/growth/briefs` | Save a brief and open the editor |
| POST | `/growth/accounts` | Refresh accounts from Postiz |
| POST | `/growth/posts` | Create or edit a local draft post |
| POST | `/growth/posts/<id>/<action>` | `submit`, `sync`, `cancel` or `discard` |
| GET | `/growth/analytics.csv` | Export metrics |

### `web/ai_video.py` and `web/frame_editor.py`

| Method | Route | Purpose |
|---|---|---|
| GET, POST | `P/scenes/ai-video` | List recent clips; request an ElevenLabs clip |
| POST | `P/scenes/ai-video/<id>/refresh` | Check progress and import the result |
| GET | `P/scenes/ai-video/reference` | Download a reference still |
| POST | `P/scenes/ai-video/gemini-import` | Animate an uploaded image locally |
| GET | `P/scenes/frames` | Clip size, frame count and version |
| GET | `P/scenes/frames/<index>` | One frame as PNG |
| POST | `P/scenes/frames` | Save edited frames as a new clip |

### `web/api_settings.py`, `web/diagnostics.py` and `web/debugger.py`

| Method | Route | Purpose |
|---|---|---|
| GET, POST | `/settings/apis` | Show and save provider settings; saved keys are never shown |
| POST | `/settings/apis/test` | One read-only connection check (Tavily is not contacted, to avoid using a search) |
| GET | `/debug` | Activity viewer |
| GET | `/debug/data` | The same data as JSON |
| GET | `/debug/download` | Download the redacted report |

`web/diagnostics.py` adds no routes of its own. It wraps every request with an
ID, a log entry and the error page, and registers the `/debug` blueprint.

---

## Command line

Run `python -m reelfactory <command> --help` for every option. A product
argument is a folder. If you give a folder of products, every product in it is
used.

| Command | Purpose | Main options |
|---|---|---|
| `script <products…>` | Print the script and caption without rendering | `--lang`, writer options |
| `photos [product]` | Find and download stock photos | `-q/--query` (required), `-n/--count`, `--source`, `--orientation`, `--sharp`, `--list`, `--to`, `--pexels-key`, `--pixabay-key` |
| `build <products…>` | Render videos | `--lang`, `--aspect`, `--out`, `--keep-temp`, render and writer options |
| `import <file>` | Preview a catalog, or create its products | `--products`, `--write` |
| `plan <products…>` | Generate calendar entries | `--start`, `--time`, `--days`, `--lang`, `--aspect`, `--platform`, `--repeat`, `--write FILE` |
| `queue` | Show the publishing calendar | `--calendar`, `--state`, `--all`, `--grace` |
| `run` | Render and publish what is due | `--calendar`, `--state`, `--products`, `--out`, `--drop`, `--now`, `--lookahead`, `--grace`, `--retries`, `--prepare-only`, render and writer options |
| `serve` | Start the browser UI | `--host`, `--port`, `--products`, `--out`, `--debug` |
| `desktop` | Open the desktop window | `--workspace`, `--products`, `--out`, `--debug` |

`script`, `build`, `run`, `serve` and `desktop` also accept `--brand`.

> `queue` shows the **calendar**, not the browser's background render queue.
> For that, open `/renders`.

**Render options** (`build`, `run`)

| Option | Values and default |
|---|---|
| `--tts` | `edge` (default), `gtts`, `gemini`, `elevenlabs`, `silent` |
| `--preset` | `ultrafast`, `veryfast`, `faster`, `medium` (default), `slow` |
| `--crf N` | Override the preset's quality; lower is better |
| `--template` | A look from `templates/` |
| `--visual-effects` | `none`, `gold_sweep`, `sparks`, `glints`, `gold` |
| `--effect-strength` | 0 to 1; default 0.7 |
| `--no-music`, `--whatsapp` | Off by default |

**Writer options** (`script`, `build`, `run`)

| Option | Purpose |
|---|---|
| `--script` | `template` (default), `ai`, `local`, `inception` |
| `--intent` | Override the product's goal |
| `--steer "note"` | Guidance for AI writers; the template writer ignores it on the CLI |
| `--variants N` | Render versions with different openings |
| `--gemini-key`, `--gemini-backup-key` | Override Gemini keys |
| `--local-url`, `--local-model`, `--local-key` | Override local-model settings |

**Exit codes:** `0` success; `1` some work failed or nothing matched, for example a
failed build, a bad catalog row or no stock results; `2` a configuration, provider
or usage error.

```bash
# Read the script first: fast, free and offline
python -m reelfactory script products/my-rack --lang en

# Quick timing check without a voice service
python -m reelfactory build products/my-rack --lang en --tts silent --preset ultrafast

# Hindi, vertical and square, sized for WhatsApp
python -m reelfactory build products/my-rack --lang hi --aspect 9:16,1:1 --whatsapp
```

---

## Environment variables

### Application flags

"Process only" means a real environment variable. Putting it in `.env` has no
effect.

| Variable | Read from | Effect |
|---|---|---|
| `REELFACTORY_WORKSPACE` | Process only | Default workspace folder |
| `REELFACTORY_SCRIPT_GRAPH=1` | Process only | Script Graph A, and background reviews when the SQLite extra is installed |
| `REELFACTORY_ALLOW_LAN=1` | Process only | Accept private LAN addresses. There is no login, so use it only on a trusted network. |
| `REELFACTORY_SECRET_KEY` | Process only | Flask session key; otherwise one is created in `.reelfactory-secret-key` |
| `REELFACTORY_LANGFUSE=1` | Process or `.env` | Metadata export |
| `REELFACTORY_LANGFUSE_CONTENT=1` | Process or `.env` | Also export redacted prompts and scripts |
| `REELFACTORY_LANGFUSE_GROWTH=1` | Process or `.env` | Also export latest view counts after a sync |
| `REELFACTORY_LIVE_EVALS=1` | Process only, tests | Allow live model evaluations |
| `REELFACTORY_EVAL_WRITER` | Process only, tests | `ai` (default), `local` or `inception` |

`serve --host 0.0.0.0` also turns on private LAN access.

Setting a process flag for one terminal session:

```powershell
$env:REELFACTORY_SCRIPT_GRAPH = "1"
python -m reelfactory serve
```

```bash
REELFACTORY_SCRIPT_GRAPH=1 python -m reelfactory serve
```

### Provider settings

These can be set in the environment or `.env`. The API settings page manages
all of them except `LOCAL_LLM_BASE_URL`, which it covers with the
`local_base_url` setting in `brand.yaml`. See
[precedence](../GUIDE.md#env-parsing-and-precedence).

| Provider | Variables | Used for |
|---|---|---|
| Gemini | `GEMINI_API_KEY`, `GEMINI_API_KEY_BACKUP` | Scripts, photo analysis, speech |
| Inception | `INCEPTION_API_KEY`, `INCEPTION_MODEL`, `INCEPTION_BASE_URL` | English scripts |
| Local model | `LOCAL_LLM_API_KEY`, `LOCAL_LLM_BASE_URL` | Scripts |
| ElevenLabs | `ELEVENLABS_API_KEY`, `ELEVENLABS_API_KEY_BACKUP`, `ELEVENLABS_API_KEYS` | Speech; clips use one key without fallback |
| Stock photos | `PEXELS_API_KEY`, `PIXABAY_API_KEY` | Photo search |
| Postiz | `POSTIZ_API_KEY`, `POSTIZ_BASE_URL` | Publishing and metrics |
| Tavily | `TAVILY_API_KEY` | Web research |
| Langfuse | `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` | Telemetry export |

---

Next: [the developer runbook](runbook.md).
