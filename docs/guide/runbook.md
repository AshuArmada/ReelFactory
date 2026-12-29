# Developer runbook

Part of the [developer guide](../GUIDE.md).

1. [Set up](#set-up)
2. [Run the tests](#run-the-tests)
3. [Regenerate the architecture diagrams](#regenerate-the-architecture-diagrams)
4. [Make common changes safely](#make-common-changes-safely)
5. [Before you open a pull request](#before-you-open-a-pull-request)
6. [Troubleshooting](#troubleshooting)

---

## Set up

Python 3.11 or newer, plus FFmpeg **and** ffprobe on PATH.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

On macOS or Linux, activate with `source .venv/bin/activate`.

| Optional extra | Install | Needed for |
|---|---|---|
| Script Graph A and reviews | `python -m pip install -r requirements-ai.txt` | `REELFACTORY_SCRIPT_GRAPH=1` and its tests |
| Langfuse export | `python -m pip install -r requirements-observability.txt` | `REELFACTORY_LANGFUSE=1` |
| Browser tests and diagrams | `python -m pip install playwright`, then `python -m playwright install chromium` | `tests/e2e/`, `scripts/render_architecture.py` |

Tests use temporary folders and never touch your own `products/` or `out/`.

---

## Run the tests

| Goal | Command | Needs |
|---|---|---|
| While you work | `python -m pytest -q -o addopts="" -m "not slow and not e2e and not evals"` | FFmpeg for some tests |
| Layer rules only | `python -m pytest -q -o addopts="" tests/test_architecture_layers.py` | Nothing extra |
| Real renders | `python -m pytest -q -o addopts="" -m slow` | FFmpeg and ffprobe |
| Browser tests | `python -m pytest -q -o addopts="" -m e2e` | Playwright and Chromium |
| Everything except live models | `python -m pytest` | All of the above |

`pytest.ini` adds `-m "not evals"` by default. A `-m` you type **replaces** that
filter; it does not combine with it. `-o addopts=""` makes the command do
exactly what it says.

Tests that need a missing tool are skipped. A green run with skips is not a full
check, so read the summary. If optional packages are not installed, their tests
skip too.

### Script Graph A

Its own tests set the flag themselves:

```powershell
python -m pytest -q -o addopts="" tests/test_script_graph.py tests/test_growth_graph.py
```

To check that existing writer behaviour also holds through the graph, run the
recovery tests with the flag on, and remove it afterwards:

```powershell
$env:REELFACTORY_SCRIPT_GRAPH = "1"
python -m pytest -q -o addopts="" tests/test_script_recovery.py
Remove-Item Env:REELFACTORY_SCRIPT_GRAPH
```

```bash
REELFACTORY_SCRIPT_GRAPH=1 python -m pytest -q -o addopts="" tests/test_script_recovery.py
```

### Evaluations

Offline scoring runs with the normal suite and calls no model:

```powershell
python -m pytest -q -o addopts="" -m "not evals" tests/test_evals.py tests/evals
```

Live evaluation calls a real model with fictional products and **may cost
money**. It runs only when you ask twice, with the flag and the marker:

```powershell
$env:REELFACTORY_LIVE_EVALS = "1"
$env:REELFACTORY_EVAL_WRITER = "ai"     # or local, inception
python -m pytest -q -o addopts="" -m evals
Remove-Item Env:REELFACTORY_LIVE_EVALS, Env:REELFACTORY_EVAL_WRITER
```

If a deliberate change alters `tests/evals/baseline_report.json`, compare the
scores before and after and explain the difference in the pull request. Do not
update the file just to make the test pass.

### Which tests cover what

| Area | Tests |
|---|---|
| Models and YAML | `tests/test_config.py`, `tests/test_workspace_settings.py` |
| Products, import, stock, collections | `tests/test_web_products.py`, `tests/test_importer.py`, `tests/test_stock.py`, `tests/test_web_stock.py`, `tests/test_web_collections.py` |
| Photo analysis | `tests/test_photo_analysis.py`, `tests/test_photo_quality.py` |
| Writers and retries | `tests/test_llm.py`, `tests/test_script_recovery.py`, `tests/test_local_scene_slots.py`, `tests/test_hosted_script.py`, `tests/test_gemini_quota.py` |
| Graph A and reviews | `tests/test_script_graph.py` |
| Line rewrite, fact check, editor | `tests/test_script_line_rewrite.py`, `tests/test_fact_check.py`, `tests/test_web_script.py`, `tests/test_scene_editor.py` |
| Rendering | `tests/test_encoding.py`, `tests/test_end_to_end.py`, `tests/test_whatsapp_export.py`, `tests/test_reel_effects.py`, `tests/test_subtitles_fonts.py`, `tests/test_video_scenes.py` |
| Speech | `tests/test_elevenlabs.py`, `tests/test_tts_sample.py`, `tests/test_voice_edge.py`, `tests/test_voice_delivery.py` |
| Queue | `tests/test_render_jobs.py`, `tests/test_render_reopen.py`, `tests/test_web_render_jobs.py` |
| Clips and frames | `tests/test_ai_video.py`, `tests/test_gemini_video.py`, `tests/test_web_ai_video.py`, `tests/test_frame_editor.py` |
| Growth | `tests/test_growth.py`, `tests/test_growth_graph.py`, `tests/test_growth_attribution.py`, `tests/test_web_growth.py` |
| Calendar | `tests/test_scheduler.py` |
| Security, diagnostics, telemetry | `tests/test_security_fixes.py`, `tests/test_api_settings.py`, `tests/test_debugger.py`, `tests/test_web_diagnostics.py`, `tests/test_telemetry.py` |
| Desktop | `tests/test_desktop.py` |

The `scripts/audit_*.py` files are longer browser and render walkthroughs on
disposable data. `scripts/audit_services.py` is different: it calls real
providers and may use quota.

---

## Regenerate the architecture diagrams

The SVG files in [`docs/architecture/`](../architecture/) are generated. Edit
the `.mmd` source, never the `.svg`.

```powershell
python -m pip install requests playwright
python -m playwright install chromium
python scripts/render_architecture.py
```

The script downloads a pinned Mermaid (10.9.3) and draws each file in headless
Chromium. It sends no project data. Commit the `.mmd` and `.svg` together.

The diagrams inside this guide are Mermaid blocks that GitHub draws directly.
Put quotes around any label that contains brackets, slashes, colons or
punctuation: `A["plan(): shot lengths"]`.

---

## Make common changes safely

### Add a product field

1. Declare it on `Product` in `domain/models.py`, with a default. If it is a
   list or has fixed choices, validate it in `Product.check_fields`.
2. For the web form: add it to `PRODUCT_FORM_FIELDS` and
   `_form_to_product_dict` in `web/helpers.py`, and to
   `web/templates/product_edit.html`. Missing the first list means clearing the
   field in the form will not remove it.
3. For AI writers: add it to `_fact_lines` in `scripting/brief.py` and increase
   `PROMPT_REVISION` in `domain/models.py`. All three writers pick it up.
4. Decide whether it is a fact. `domain/fact_check.py` treats new product fields
   as facts automatically. If yours is a setting, add it to `_PRODUCT_SKIP`.
5. For CSV import: add it to `TEXT_FIELDS` or `LIST_FIELDS` in
   `storage/catalog.py`.
6. Test loading, clearing and the prompt.

### Add a brand field

1. Declare it on `Brand` in `domain/models.py`. Never add a secret here.
2. Add it to the matching `BRAND_…_FIELDS` list in `web/helpers.py`, and to
   `brand.example.yaml` if people will edit it by hand.
3. If a script may state it as a fact, add it to `BRAND_FACTS` in
   `domain/fact_check.py`.

### Add a render setting

A setting has to survive the form, the queue and a saved preset:

1. `RenderOptions` in `pipeline/options.py`, then use it in `pipeline/`.
2. `_render_flags` in `cli.py` and `_render_args` in `web/helpers.py`.
3. `OPTIONAL_SETTINGS` in `jobs/render_jobs.py`, with the default that old
   recipes should get. Also pass it to `RenderOptions(…)` in
   `RenderQueue._render`.
4. `validate_preset` and `recipe_form` in `web/render_jobs.py`, `_build_page_ctx`
   in `web/app.py`, and `web/templates/build.html`.
5. Extend `tests/test_render_jobs.py` and `tests/test_render_reopen.py`.

### Add a script writer

1. **Transport:** create a client in `providers/llm/` with `capabilities` and a
   `complete()` method decorated with `@observed_completion("name")`. Finish
   with `completed(…)` so tokens and latency are recorded. Own your retries
   here, and never put a key, URL or raw response in an error message.
2. **Writer:** create a module in `scripting/` with `build()` and
   `rewrite_scene()`. Start with `writer_override`, then use
   `write_with_length_retry` and `rewrite_scene_with_retry`. Do not write a new
   prompt.
3. **Dispatch:** add the name to `SCRIPT_CHOICES` and to both `_build_segments`
   and `_rewrite_scene` in `scripting/service.py`.
4. **Errors:** if you add an exception class, catch it wherever
   `HostedScriptError` is caught: `cli.py`, `web/routes_scripts.py`,
   `web/routes_builds.py`, `web/growth.py` and `web/diagnostics.py`.
5. **Settings:** update `PROVIDERS`, `CAPABILITIES`, `PROVIDER_MARKS` and
   `test_provider` in `web/api_settings.py`, plus `.env.example`. Add a readiness
   check in `runtime/preflight.py`, supplied through `_composition.py`.
6. **Labels:** `WRITER_LABELS` in `growth/briefs.py`, `SUGGEST_WRITERS` and
   `_suggest_caller` in `web/growth.py`, `_script_tag` in `pipeline/build.py`,
   and the allowlists in `observability/langfuse_sink.py`.
7. **Tests:** mock the HTTP call. Follow `tests/test_llm.py` and
   `tests/test_hosted_script.py`.

### Add a voice backend

Add a branch to `synthesize()` in `providers/tts/voice.py` that returns one audio
file per line. Then update `TTS_CHOICES` in `pipeline/build.py`, the cache
identity in `_tts_sample` in `web/helpers.py` (a missing voice setting would
replay old audio), and `_CHOICES["backend"]` in `observability/langfuse_sink.py`.

### Add a scene role

Update `ALL_ROLES` and `segment_plan` in `domain/script_rules.py`, `ROLE_STYLE`
in `pipeline/subtitles.py`, and `PAUSE_BY_ROLE` in `providers/tts/voice.py`. If
the role should be highlighted word by word, add it to `KARAOKE_ROLES`. A role
missing from `ROLE_STYLE` silently uses the body style.

### Add a visual look

Add `templates/<name>.yaml`. No code is needed. Unknown keys and invalid
transitions are rejected when the look is loaded. The fields are described by
`Template` in `domain/looks.py`.

### Add a web route

1. Put it in the matching `web/routes_*.py`, inside `register(app, ctx)`. For a
   separate feature area, create a blueprint and register it in `create_app`.
2. Resolve folders with `helpers._safe_product_dir` or `_safe_child_dir`. Never
   join a user-supplied name to a path yourself.
3. If you change `product.yaml`, use `@ctx.product_transaction` or `file_lock`.
4. Every POST form needs this hidden field, or it fails with "The page has
   expired". JavaScript sends the same token as `X-CSRF-Token`.

   ```html
   <input type="hidden" name="_csrf_token" value="{{ request_token() }}">
   ```

5. On a handled failure, call `record_failure(exc)`, keep the user's posted
   text, and return a 4xx or 5xx status.
6. Make the main path work without JavaScript, then enhance it.
7. Add the route to the [reference](reference.md).

### Add a module or package

Put it in the lowest layer that has everything it needs. If a lower layer must
call a higher one, add a slot to `_bindings.py` and fill it in
`_composition.py`. A new top-level package needs an entry in `_ALLOWED` in
`tests/test_architecture_layers.py`, and a new third-party import needs one in
`_EXTERNAL`. Do not add new compatibility aliases.

### Rules that apply everywhere

- Recipes, logs and telemetry must never contain a credential or provider URL.
- Do not retry an operation that costs money or publishes something. Save an
  `uncertain` state and let the user decide.
- Do not overwrite a finished video or an original photo.
- A new trace name or label reaches Langfuse only after you add it to the
  allowlist. Consider first whether it could identify a person or product.

---

## Before you open a pull request

```powershell
python -m pytest -q -o addopts="" -m "not slow and not e2e and not evals"
python -m pytest -q -o addopts="" -m slow      # if rendering changed
python -m pytest -q -o addopts="" -m e2e       # if templates or JavaScript changed
git diff --check
```

Check that `git status` lists no `brand.yaml`, `.env`, product folder or
database. Update this guide when you change a flow, route or flag.

---

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `'ffmpeg' was not found` | FFmpeg is not on PATH | Install it, then open a new terminal |
| Hindi captions show empty boxes | No Devanagari font | Install Noto Sans Devanagari, or set `font_hi` in `brand.yaml` |
| `unknown setting(s)` or `unknown field(s)` | A typo in YAML, or an undeclared field | Fix the name on the repair page |
| `REELFACTORY_SCRIPT_GRAPH=1` does nothing | It is in `.env`, or the extras are missing | Set a real environment variable and install `requirements-ai.txt` |
| AI scripts ignore the photos | Photo analysis is stale or missing | Press **Analyze photos** again |
| "The page has expired" | Missing or old CSRF token | Reload; for a new form, add the hidden field |
| "Unrecognized server host" | Opened through an unexpected hostname | Use `127.0.0.1` or `localhost` |
| Queued jobs wait after a restart | Jobs do not resume on their own | Press **Start waiting jobs** on the Renders page |
| A job is `interrupted` | The server stopped mid-render | Check its outputs, then retry |
| A post is `uncertain` | Postiz did not confirm | Check Postiz, then sync with its post ID; do not create a second post |
| Imports fail with odd `collections` errors | Python was started inside `reelfactory/` | Run from the repository root |

When reporting a problem, include the `X-Request-ID` or the error reference and
the matching lines from `logs/reelfactory.log`.
