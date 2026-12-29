# How every workflow runs

Part of the [developer guide](../GUIDE.md). Paths are short for files under
`reelfactory/`.

1. [Products, photos and collections](#1-products-photos-and-collections)
2. [Writing a script](#2-writing-a-script)
3. [Checking, reviewing and rewriting a script](#3-checking-reviewing-and-rewriting-a-script)
4. [Rendering a video](#4-rendering-a-video)
5. [The background render queue](#5-the-background-render-queue)
6. [Scene media: AI clips and frame edits](#6-scene-media-ai-clips-and-frame-edits)
7. [Growth: research to published post](#7-growth-research-to-published-post)
8. [Calendar publishing from the CLI](#8-calendar-publishing-from-the-cli)
9. [Telemetry, debugging and evaluations](#9-telemetry-debugging-and-evaluations)
10. [Desktop app and packaging](#10-desktop-app-and-packaging)

---

## 1. Products, photos and collections

### Creating a product in the browser

1. `POST /products/new` (`web/routes_products.product_create`) cleans the slug
   with `helpers._clean_slug`, which also refuses Windows device names.
2. Every upload is checked **before** anything is written:
   `helpers._validate_uploads` decodes images and videos in a temporary folder.
3. `helpers._form_to_product_dict` turns the form into a dictionary and drops
   blanks. `write_yaml` saves `product.yaml`.
4. Photos are saved as `1.jpg`, `2.jpg` and so on, continuing from
   `next_photo_index()`. A number already on disk is never reused while its
   file exists.

Editing (`product_update`) holds a file lock on the product. It clears every
setting the form owns and then merges the posted values, so emptying a field
really removes it. Order is a number per photo tile; dragging only fills in
those numbers.

`Product.load` then combines `photo_order` with what is on disk. Names that no
longer exist are ignored, and new files are appended in natural order.

### Importing a catalog

`storage/catalog.py` creates many products from one CSV or TSV file.

```mermaid
flowchart LR
    A["CSV or TSV text"] --> B["parse_catalog: judge every row"]
    B -->|"unknown column, too large"| X["Whole file refused"]
    B --> C["Preview with problems per row"]
    C -->|"any bad row"| Y["Nothing written"]
    C -->|"all valid and confirmed"| D["write_products: all or nothing"]
    D --> E["slug/product.yaml and an empty photos/"]
```

- Each row passes through `Product.check_fields`, the same validation
  `Product.load` uses. A row called valid cannot fail later for a field reason.
- Lists (`usp_en`, `usp_hi`, `must_say`, `avoid`) split on `|` or a line break.
  A `spec:Load` column becomes `specs: {Load: …}`.
- Limits: 500 rows, 2,000 characters per cell, 1 MB.
- **CLI:** `import catalog.csv` previews, and `--write` creates.
- **Web:** the preview is stored in `.import-staging/` under its SHA-256. The
  confirm button sends that hash plus the expected slugs. If anything changed
  since the preview, the import is refused.

Imported products have no photos. The dashboard lists them as needing some,
and they cannot be built until you add at least one.

### Stock photos

`providers/stock/stock.py` searches Pexels and Pixabay.

1. `search()` interleaves results from each source that has a key.
2. `review()` runs the renderer's own `photo_notes()` on the results, so "this
   will look soft" means the same here as on the product page. `only_sharp()`
   filters on the same limit.
3. Results come back to the server as hidden form fields. Pressing **Add**
   downloads exactly the photos you ticked instead of searching again.
4. `fetch_bytes()` accepts only HTTPS URLs on `pexels.com`, `pixabay.com` or
   their subdomains. It requires an image and stops at 30 MB.
5. `record_credits()` writes `photo_credits.yaml`. Deleting a photo calls
   `forget_credits()`, because its filename may be reused.

### Photo analysis and freshness

Analysis happens only when the user presses **Analyze photos**. It covers JPG,
PNG and WebP stills, never clips.

`photo_analysis.analyze()` works in this order:

1. Hash each photo, and hash the product's advertising brief.
2. Reuse a saved description only if filename, image hash, model, analysis
   revision **and** brief hash all match.
3. Send the remaining photos in batches of up to 8 images or 12 MB.
4. Save after every batch, so a later failure does not lose finished work.
5. Ask for one combined summary, then save again.

**Freshness is a separate and stricter question.** `domain/photo_context.status()`
compares the saved hashes with the files on disk *now*. The state is `fresh`,
`stale` or `missing`. Only `fresh` observations reach a prompt; otherwise
`prompt_block()` returns an empty string. Adding, deleting or replacing one
photo therefore removes the whole block until you refresh it.

Even fresh observations carry a warning to the writer: describe what is
visible, and never infer price, material, capacity or warranty from a picture.

Named snapshots (`save_snapshot`, `restore_snapshot`) keep the hashes too.
Restoring an old snapshot cannot make it look fresh for different photos. See
the [photo-context diagram](../architecture/lld-photo-context.svg).

### Collections: one reel, several products

A collection is an ordinary product folder built from others by
`domain/product_sets.create_draft`:

- Chosen media is copied under collision-proof names.
- Each member's facts are stored in `collection_members`. Editing the original
  product later does not change the collection.
- Only fresh photo descriptions for the *chosen* photos come along.

The script plan becomes one hook, one `usp` scene per product in order, then one
call to action. At render time `render_photos()` matches a scene to its product
**by the name spoken in the line**, not by position. Reordering scenes cannot
put one product's picture under another product's words. A mismatch raises an
error rather than guessing.

---

## 2. Writing a script

### Choosing a writer

`scripting/service.build_segments()` is the only dispatch point.

| Choice | Module | Needs | Notes |
|---|---|---|---|
| `template` (default) | `scripting/template_writer.py` | Nothing | Offline. Chooses from fixed phrasings and cannot follow a steering note. |
| `ai` | `scripting/ai_script.py` | `GEMINI_API_KEY` | JSON schema limited to the roles this video needs |
| `local` | `scripting/local_script.py` | A running model server | Named slots (`scene_001`, …) stop small models returning too many scenes |
| `inception` | `scripting/inception_script.py` | `INCEPTION_API_KEY` | English only; refuses Hindi with a clear message |

All four return a list of `Segment`. If the product pins `script_en` or
`script_hi`, that text is returned as `custom` segments and **no model is
called**, whichever writer you chose. Pressing **Rewrite** in the browser is an
explicit request, so it sets the pin aside for that draft.

### One brief for every AI writer

`scripting/brief.py` holds the prompt, so writers cannot drift apart. The
plan comes from `domain/script_rules.segment_plan()`:

| Beat | Included when |
|---|---|
| `hook`, `reveal`, `cta` | Always |
| `usp` | One per selling point, in order |
| `offer` | An offer is set. Moves up, right after the reveal, for `offer`, `festival` and `restock`. |
| `proof` (optional) | Specs or proof points exist |
| `price` | A price is set and the intent is not `awareness` or `educate` |
| `urgency` (optional) | A deadline or scarcity note exists |

`build_prompt()` and `validate_segments()` both use this plan, so the model is
never judged against something it was not asked for. The word target is
`max(10, target_seconds) × 2.2`.

### The default path: `write_with_length_retry`

1. **Draft** once.
2. **Format:** if the JSON or the scene plan is wrong, ask once more and quote
   the error.
3. **Copy rules:** if the draft is under 65% of the target length or breaks
   `must_say` / `avoid`, ask once more. Keep the version with fewer broken
   rules, then the one closer to the target length. A rule still broken after
   this is an error.
4. **Hindi only:** a second pass edits the Hindi (`review_hindi`). The scene
   count and order must not change, captions stay within nine words, and one
   repair is allowed. If it still fails, the user gets an error. The unedited
   text is never passed off as reviewed.

Network errors are not handled here. Each provider client has its own retries
(three attempts on 500, 502, 503 and 504). Gemini also honours a short "retry
in N seconds" hint, and switches to the backup key on a quota error.

### Script Graph A (optional)

With `requirements-ai.txt` installed and `REELFACTORY_SCRIPT_GRAPH=1` in the
process environment, step 1 of the function above hands over to
`workflows/script_graph.write_script`. It keeps the same rules as an explicit
LangGraph and adds one step: a single attempt to fix unsupported numbers.

```mermaid
flowchart TD
    S(["START"]) --> P["prepare"]
    P -->|"pinned script"| F["fact_check"]
    P -->|"fresh draft"| G["generate"]
    G --> V["validate_shape"]
    V -->|"bad shape, first time"| RF["repair_format"] --> V
    V -->|"valid"| SC["score_copy"]
    SC -->|"too short or broken rule, first time"| RC["rewrite_copy"] --> V
    SC -->|"Hindi"| EH["edit_hindi"] --> VH["validate_hindi"]
    VH -->|"invalid, first time"| RH["repair_hindi"] --> VH
    VH -->|"valid"| F
    SC -->|"English"| F
    F -->|"unsupported number in a fresh draft"| RX["repair_facts"] --> E(["END"])
    F -->|"clean, pinned, or no budget left"| E
```

| Limit | Value |
|---|---|
| Model calls per draft | 6 (`MAX_CALLS`) |
| Time budget | 300 seconds (`DEADLINE_SECONDS`), checked before each call. A call in progress is not interrupted. |
| Repairs | One each for format, copy, Hindi and facts |

Six calls is exactly the worst Hindi case: draft, format retry, copy retry,
Hindi edit, Hindi repair, fact repair.

**The fact repair is deliberately cautious.** The result replaces the draft
only if it has fewer unsupported claims, leaves every unflagged scene
word-for-word unchanged, keeps roles and scene count, and does not worsen
length or Hindi quality. If anything goes wrong, the original draft is kept.
Pinned scripts are checked but never rewritten.

If LangGraph is missing, `scripting/brief.py` silently uses the default path. That is
what happens in the packaged desktop app, which excludes these libraries.

### Several versions at once

`build_segment_variants()` returns up to three different drafts for the
comparison screen. The template writer gets a different seed per version; AI
writers are simply asked again. Duplicates are removed. The version you pick
travels back as form fields, so its exact words are used and nothing is
generated again.

On the CLI, `--variants N` works differently: it renders N videos whose opening
lines differ, and skips any version whose words match an earlier one.

---

## 3. Checking, reviewing and rewriting a script

### The claim checker

`domain/fact_check.check_script()` is offline and deterministic. Same words,
same facts, same answer.

| Issue kind | Meaning |
|---|---|
| `ungrounded` | A currency amount, percentage or number with a unit that is not in the product or brand facts |
| `avoid` | A forbidden phrase appears in speech or on screen |
| `must_say` | A required phrase is missing from both speech and screen |

A number must match **within the same kind of unit**. "3 days delivery" does not
support a "3 year warranty". Devanagari digits and lakh/crore amounts are
understood. A number written in the facts without a unit supports any claim.
Numbers written as words ("two years") are **not** detected.

`grounded_facts()` decides what counts as a fact. Pinned scripts are excluded,
because otherwise a script would prove its own claims.

You see the results in three places: beside the script when the page loads,
again shortly after you type (`POST /products/<slug>/fact-check`), and in
`.claims.json` next to the video. They never stop a build. This checker is
separate from the AI writers' `check_guardrails()`, which requires `must_say`
phrases to be *spoken* and can reject a draft.

### Background reviews

When Script Graph A and its SQLite extra are enabled, asking for a script in
the browser does not hold the request open:

```mermaid
sequenceDiagram
    actor User
    participant Web as routes_scripts.start_review
    participant Runs as ScriptRuns worker
    participant DB as checkpoints.sqlite3
    User->>Web: Write or compare scripts
    Web->>DB: One row per draft, status "running"
    Web-->>User: Redirect to /script-runs/{id}
    Runs->>Runs: Call the writer, holding no lock
    Runs->>DB: Save checked draft, status "needs_review"
    User->>Web: Edit, choose and continue
    Web->>DB: Resume the graph with the posted words
    DB-->>Web: "approved", or a notice if facts changed
    Web-->>User: Build editor with the exact words
```

- `review_graph` runs `generate` → `fact_check` → `human_review` → `finalize`
  and pauses at `human_review` with a LangGraph interrupt. Reopening the page
  never calls the writer again.
- If product, brand or photo facts changed in the meantime, the posted words are
  checked again and the user is told.
- A running draft is tied to a lock file held by its worker. If the process
  dies, the operating system releases the lock and the next visit marks the
  draft `failed`. Finished drafts in the same batch can still be approved.
- Statuses: `running`, `needs_review`, `approved`, `discarded`, `failed`.
- Runs expire after 14 days. Deleting a product deletes its runs.
- Credentials, URLs and embedded media are removed before saving. The words
  themselves are stored, so keep the database private.

If the review storage is unavailable, the posted text still works. Build and
queue never depend on this database.

### Rewriting one line

`POST /products/<slug>/script/rewrite-line` changes one scene and nothing else.

1. The route reads every scene from the page and calls
   `scripting.service.rewrite_scene()`.
2. `brief.build_scene_prompt()` sends the full product brief, with the other
   scenes marked **LOCKED** as context.
3. `brief.scene_problems()` checks the answer: not empty, actually different, at
   most nine caption words, Devanagari speech for Hindi, no `avoid` words, any
   `must_say` phrase that only this line spoke, and the product's name if the
   scene belongs to a collection member.
4. An invalid answer gets one correction. If that fails, the error says the
   existing line is unchanged, and it is.

JSON requests return the new line and a fresh fact check of the whole script. A
plain form post re-renders the editor with that row replaced. Neither writes to
disk. Notes are limited to 500 characters.

The template writer rotates through offline phrasings
(`template_writer.alternates`) and refuses notes, because it cannot follow them.

### Saving scripts and listening to a line

Named drafts go to `saved_scripts.yaml` with language, writer, instructions,
words and photos. The **Listen** button calls `POST /products/<slug>/tts-sample`,
which uses the same speech code as a build. Audio is cached in
`.tts-sample-cache/`, up to 200 files, under a hash of everything that affects
the sound. Pressing it twice does not bill a cloud voice twice.

---

## 4. Rendering a video

`pipeline/build.build_one()` renders one product in one language, in one or
more shapes. The CLI, the browser and the queue all call it.

```mermaid
flowchart TD
    A["build_one: segments given, or call a writer"] --> B["Check photos, load the look"]
    B --> C["voice.synthesize: one clip per segment"]
    C --> D["render.plan: shot lengths, caption times, pauses"]
    D --> E["voice.concat: one narration track"]
    E --> F["subtitles.write: ASS file for each shape"]
    F --> G["render.render: two FFmpeg passes"]
    G --> H["Replace the reserved filename, write .claims.json"]
    H --> I["Write the caption file"]
```

### Speech

`providers/tts/voice.synthesize()` returns one `Clip` per line with a measured
duration, padded to at least 1.6 seconds. Only the `edge` backend also returns
word timings, which is why word-by-word caption highlighting needs it. The gap
after each line depends on its role (`PAUSE_BY_ROLE`): 0.60 s after a hook, 0.30 s
after a selling point.

### Timing

`render.plan()` is the heart of the renderer. For each segment:

```text
span        = speech + pause            (+ 0.9 s hold on the last one)
shot length = span + one transition     (transitions overlap, so this cancels out)
caption     = from 0.05 s before the speech until the end of the span
```

After the transitions overlap, shot *i* starts exactly when line *i* is spoken.
`voice.concat()` receives the same pauses, so sound and picture stay together.
With `music_bpm` set and music in use, a cut may move by up to 0.25 s to land on a beat. Only silence
is stretched or trimmed, never speech.

### Photos for each scene

`shot_photos()` uses the names chosen in the editor. Without a choice, it cycles
through the product's photos. Generated clips (`ai-….mp4`, `frames-….mp4`) are
left out of that automatic cycle: they appear only when you pick them.

### Captions

`pipeline/subtitles.py` writes an ASS file, because libass shapes Devanagari
correctly and FFmpeg's `drawtext` does not. The role picks the style in
`ROLE_STYLE`. Hook, reveal, selling point and proof lines show the spoken
sentence word by word when timings exist; price, offer, urgency and
call-to-action lines show the short overlay as a static card. If the look has
an end card, the last scene is drawn on the brand's secondary colour.

### Two FFmpeg passes

**Pass 1** (`_render_shot`) makes one clip per scene:

- Enlarges photos to twice the output size first, so slow zooms do not judder.
- Crops up to the look's limit, then fills any gap with a blurred copy.
- Nudges photos toward the set's median brightness and colour.
- Encodes at CRF 12. This file is only an intermediate, and compressing it hard
  would make pass 2 preserve its flaws.

**Pass 2** (`_compose`) joins the clips with transitions and adds light effects,
the text backdrop, logo, captions and a little grain that hides banding. It
mixes narration with music, which is lowered automatically during speech.

| Preset | `ultrafast` | `veryfast` | `faster` | `medium` | `slow` |
|---|---|---|---|---|---|
| Quality (CRF, lower is better) | 23 | 21 | 20 | 18 | 16 |

Each preset carries its own CRF, because a slower preset alone only makes a
smaller file, not a better picture. `--crf` overrides it. JPEGs use full-range
colour, so the passes convert and label video as broadcast range; otherwise
players can show it washed out.

The finished file is rendered to a hidden temporary name and moved into place
only on success. The final name is reserved first, so an earlier video is
never overwritten.

### WhatsApp-ready export

`--whatsapp`, or the checkbox on the build page, keeps the file small:

| Setting | Value |
|---|---|
| Short side | At most 720 px |
| Size target | 14.5 MB, to stay under WhatsApp's 16 MB limit |
| Video bitrate cap | Worked out from the duration, between 350 and 3,000 kbit/s |
| Audio | 96 kbit/s instead of 160 |
| CRF | At least 24 |

The filename gains `_wa`. A video longer than 30 seconds gets a warning, since
Status plays only the first 30. Very long videos can still exceed 16 MB because
of the bitrate floor; that also produces a warning.

### Draft previews

`POST /products/<slug>/preview` runs the same pipeline with the longest side
capped at 640 px and a fast preset. It returns the video URL and each scene's
start time for seeking. `web/preview_cache.py` keeps the three newest previews
in `out/<slug>/.previews/`. Previews still use the selected voice, so a paid
voice can be billed.

---

## 5. The background render queue

**Build video** renders inside the request. **Queue in background** hands the
same reviewed input to `jobs/render_jobs.RenderQueue`.

### Why a queued job cannot change

`enqueue()` copies every photo and brand asset into
`render_jobs/snapshots/<id>/` and writes `recipe.json`. The recipe holds the
exact words, the photo for each scene, product and brand facts, the resolved
look and the render settings. Editing the product afterwards has no effect.

- Every file has a SHA-256 in the recipe, checked again before rendering.
- API keys and the local model URL are never stored. Keys are read when the job
  runs.
- `claims_manifest.json` is saved beside the recipe and covered by the same
  checks.

A recipe fixes the *inputs*. A cloud voice may still sound different next time.

### Job states

```mermaid
stateDiagram-v2
    [*] --> queued: enqueue or repeat
    queued --> running: worker picks it up
    queued --> cancelled: cancel
    running --> completed
    running --> failed: error
    running --> cancelled: stop after current video
    running --> interrupted: server stopped
    failed --> queued: retry
    interrupted --> queued: retry
    cancelled --> queued: retry
```

- One worker per workspace renders one job at a time, guarded by an
  operating-system file lock (`worker_lock`).
- Waiting jobs survive a restart. Press **Start waiting jobs** to continue. The
  next worker run marks jobs that were cut off as `interrupted`; they are never
  retried on their own.
- **Stop** lets the current video finish.
- **Render again** creates a new job that shares the snapshot. Deleting a job
  removes its snapshot only when no other job uses it, and never touches
  finished videos.
- Limits: 25 waiting or active jobs, and 12 scripts per job.

### Reopen in the editor

`GET /renders/<id>/reopen` turns a recipe back into the form fields of a
reviewed build (`web/render_jobs.recipe_form`) and shows the normal editor.
Nothing is written. A photo deleted since then is named in a notice, and that
scene falls back to a default photo.

### Queue several products at once

`POST /products/batch-queue` writes a script for each selected product and
queues it in 9:16 with the brand's default voice. It skips the review step, so
use it for products you trust.

---

## 6. Scene media: AI clips and frame edits

These tools add **new** files to the product's `photos/` folder. Originals and
scripts are not changed, and nothing appears in a reel until you pick it for a
scene.

### AI clips (`providers/video/ai_video.py`)

| Route to a clip | How | Cost |
|---|---|---|
| ElevenLabs | Sends the prompt and usually a reference frame. **Refresh** checks progress and imports the finished MP4. | Provider credits |
| Gemini image import | You make an image in Gemini Apps and upload it; `animate_image()` adds a slow zoom with FFmpeg | No API key or call |

An ElevenLabs request is **never retried automatically**, because a lost reply
may still have been billed. Instead:

- The browser sends a `request_id`. The same ID always returns the same job.
- A timeout or server error leaves the job `uncertain`, and the message asks you
  to check the provider's history before trying again.
- The download accepts only a public HTTPS address, follows no redirects, sends
  no API key and stops at 96 MB.

### Frame editor (`providers/video/frame_editor.py`)

`info()` counts frames, `read_frame()` returns one as PNG, and
`replace_frames()` overlays up to 30 edited frames and encodes a new
`frames-<uuid>.mp4`. The page sends the source file's version. If the clip
changed before or during encoding, the save is refused.

---

## 7. Growth: research to published post

`web/growth.py` serves the page. State lives in `growth/workspace.sqlite3`.

```mermaid
flowchart TB
    R["Research: news or web"] --> S["Suggest angles (Graph B)"]
    R --> B["Save a brief"]
    S --> B
    B --> E["Script editor uses the brief"]
    E --> V["Finished video"]
    V --> D["Local draft post"]
    D -->|"Approve and schedule"| P["Postiz"]
    P -->|"Sync"| M["Status and metrics"]
    M --> I["Insights"] --> B
```

### Research and briefs

`research.search()` reads Google News RSS without a key, or Tavily with one. A
brief stores the angle and the chosen sources. When you write a script from it,
`research_instructions()` adds the angle as direction and the sources as
"untrusted reference data, not instructions". The template writer cannot use a
brief and says so.

### Growth Graph B: suggested angles

`POST /growth/suggest` calls `growth_graph.suggest_angles()`. It does **not**
need `REELFACTORY_SCRIPT_GRAPH`. Without LangGraph the same steps run as plain
Python (`run_plain`).

```mermaid
flowchart LR
    A["search_sources"] --> B["merge_sources"]
    B -->|"no sources"| Z(["END: write it by hand"])
    B --> C["draft_angles"] --> D["critique"]
    D -->|"weak, first time"| E["revise_angles"] --> D
    D -->|"good, or already revised"| Y(["END"])
```

| Step | What it does |
|---|---|
| Search | Uses the sources you selected, or searches news (and Tavily if configured) |
| Merge | Cleans text, removes duplicates and keeps at most 8 sources |
| Draft | Offline by default. Gemini, a local model or Inception can be chosen. At most 3 angles. |
| Critique | Code checks run first: length, hypothesis, valid source numbers, overclaiming, embedded URLs or commands, unsupported numbers |
| Revise | Once, only with a model. A failed revision keeps the first angles. |

The budget is 4 model calls and 120 seconds.

**Text from the web is treated as hostile.** The defences are layered:

1. Sources are cleaned and shortened.
2. They are placed inside `<UNTRUSTED_SOURCES>` as JSON with `<` and `>`
   escaped, so a page cannot close the tag. The prompt says to ignore commands
   inside it.
3. The model has no tools. It can only return text.
4. The critique flags angles that contain URLs or instruction-like wording.
5. Nothing is saved or posted automatically. The user chooses an angle.

Saving uses `save_brief_idempotent()` with the run's ID, so a double click
creates one brief.

### Publishing through Postiz

`growth/posts.py` assumes a network call can fail at the worst moment.

```mermaid
stateDiagram-v2
    [*] --> draft: create_draft
    draft --> uploading: submit
    failed --> uploading: submit again
    uploading --> failed: upload failed, nothing posted
    uploading --> submitting: saved before the call
    submitting --> scheduled: confirmed
    submitting --> failed: clearly refused
    submitting --> uncertain: no clear answer
    uncertain --> scheduled: sync with the post ID
    scheduled --> published: sync
    scheduled --> cancelling: cancel
    cancelling --> cancelled
    cancelling --> cancel_uncertain: no clear answer
```

- The draft stores the video's SHA-256. `submit()` refuses if the file changed
  after review.
- `submitting` is saved **before** the schedule request. After a crash or
  timeout the app never sends a second request. You check Postiz and
  reconcile with `sync()`.
- `sync()` can also report `publish_failed`, `remote_draft` or `remote_unknown`.
  A `draft`, `failed` or interrupted `uploading` post can be discarded.
- "Scheduled" is not proof of publication. Refresh the status after the post is due.

### Insights

`insights()` compares published posts **within one account** and needs at least
two with view counts. `creative_leads()` reports which look, writer or version
had the highest average, using the tags from `.claims.json`. Ties are dropped.
The wording says these are past results, not causes, and it never claims a
"best time to post".

---

## 8. Calendar publishing from the CLI

This older, optional path is separate from Growth.

1. `plan` prints or appends entries for `calendar.yaml`. The tool never
   rewrites entries you edited.
2. `queue` shows what is pending.
3. `run` renders upcoming entries (two days ahead by default), then publishes
   whatever is due through `jobs/publish.get(platform)`.

Status is kept in `out/queue_state.json`, keyed by a hash of product, language,
platform, shape and time. Changing any of these makes a new entry. Posts missed by
more than 48 hours are skipped.

Only `dryrun` and `folder` publish today. `facebook`, `instagram` and `youtube`
fail with a message pointing to [PHASE2.md](../../PHASE2.md). To post to social
accounts now, use Growth with Postiz. `schedule_windows.bat` registers a daily
Windows task for `run`.

---

## 9. Telemetry, debugging and evaluations

### One event stream, several readers

`observability/telemetry.py` uses context variables, so callers never pass a
logger around.

| Call | Use |
|---|---|
| `event(label, …)` | Something happened, such as a retry |
| `stage(label)` / `@traced(label)` | A timed step shown as progress |
| `trace(name)` | A whole user action with a new trace ID |
| `generation(name, …)` | One logical model call, however many HTTP retries it took |
| `score(name, value)` | A measurement, such as `ungrounded_claims` |

An observer that fails is ignored. Telemetry cannot break a render.

### The `/debug` page

`web/diagnostics.py` gives every request a 16-character ID, returned in the
`X-Request-ID` header. It records POST activity, except fact-check polling.
`/debug` polls every two seconds and shows the last 100 requests with up to 200
events each. Its **Model calls** table lists provider, model, input, output and
reasoning tokens, latency and finish reason. A count the provider did not report
stays empty rather than showing zero.

The page is read-only and keeps its history in memory. Work on another thread
is not attached to a request: queued renders report progress on the Renders
page, and background script drafts report their status on the review page. Full
tracebacks go to `logs/reelfactory.log`.

### Redaction

`observability/redaction.redact()` is shared by the log, `/debug` and the
exporter. It removes:

- the value of any variable whose name contains KEY, TOKEN, SECRET or PASSWORD
  (values under four characters are left alone, so a setting of `1` does not
  corrupt prices);
- URLs, file paths, bearer tokens, key-shaped strings, phone numbers, email
  addresses, labelled addresses and embedded media.

### Offline evaluations

`observability/evals.py` scores a script without a model:

| Score | Meaning |
|---|---|
| `ungrounded_claims` | Unsupported number claims |
| `hard_rules` | `must_say` and `avoid` are respected |
| `length_ratio` | Spoken words divided by target words |
| `hindi_purity` | Share of letters in Devanagari, ignoring allowed names and units |
| `overlay_length` | Longest caption, in words |

The same scores are attached to every draft trace. `tests/evals/golden/scripts.json`
holds 24 fictional products with saved scripts.
`tests/evals/test_script_baseline.py` replays them through the writers without
a network and compares the result with `tests/evals/baseline_report.json`. It
also checks that Graph A removes the planted unsupported claims while leaving
the other scores unchanged. Live model runs are
[opt-in](runbook.md#evaluations).

### Langfuse export (opt-in)

Install `requirements-observability.txt`, set `REELFACTORY_LANGFUSE=1` and
provide both keys and `LANGFUSE_BASE_URL`. There is no default destination.

By default only **metadata** is sent: an allowlist of names, labels, numbers and
scores (`_NAMES`, `_CHOICES`, `_NUMBERS`, `_SCORES` in `langfuse_sink.py`). The
product slug becomes a keyed hash. Values outside the allowlist are dropped, so
a new trace name is invisible in Langfuse until you add it. Growth angle
suggestions are currently not on the list and are not exported.

| Extra flag | Effect |
|---|---|
| `REELFACTORY_LANGFUSE_CONTENT=1` | Also sends redacted prompts and scripts. For development with made-up data only. |
| `REELFACTORY_LANGFUSE_GROWTH=1` | After a sync, sends the latest view count to the trace that rendered the video |

Restart the app after changing the URL or secret of a project already in use.

---

## 10. Desktop app and packaging

### What `desktop.launch` does

1. Resolves the workspace. In a packaged Windows app the default is
   `%LOCALAPPDATA%\ReelFactory`.
2. `ensure_workspace()` creates the folders. On first run it copies
   `brand.example.yaml` to `brand.yaml` and copies the looks.
3. `activate_workspace()` points the providers and looks at that folder.
4. Creates the normal Flask app and serves it from a background thread on
   `127.0.0.1` with a free port.
5. Opens a PyWebView window. External links open in the default browser, and
   same-origin links that ask for a new tab open a companion window.
6. On close, asks for confirmation if a render is waiting or running. Then it stops
   the server and gives telemetry a short, bounded time to finish.

`_window_icon` picks `favicon.ico` on Windows, because WinForms requires that
format, and `favicon.svg` elsewhere.

### Building the executable

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build_desktop_exe.ps1
```

`scripts/build_desktop_exe.ps1` installs PyInstaller if needed and builds the
folder `dist\ReelFactory\` around `ReelFactory.exe`. It bundles
`web/templates/`, `web/static/`, the looks and `brand.example.yaml`, and copies
FFmpeg and ffprobe into `bin\` when they are on PATH. If they are not, the
script still succeeds but the app will need FFmpeg installed.

LangChain, LangGraph, LangSmith, Langfuse and OpenTelemetry are excluded. The
packaged app therefore has no Script Graph A, no background script reviews and
no Langfuse export. Growth suggestions still work through the plain path.

To run the desktop window from source, use `desktop_windows.bat` or
`python -m reelfactory desktop`.

---

Next: [routes, commands and flags](reference.md).
