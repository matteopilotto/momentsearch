# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## How to work here

Behavioral guidelines to reduce common LLM coding mistakes. They bias toward caution over
speed — for trivial tasks, use judgment.

**1. Think before coding.** Don't assume, don't hide confusion, surface tradeoffs. State
assumptions explicitly; if uncertain, ask. If multiple interpretations exist, present them
instead of silently picking one. If a simpler approach exists, say so — push back when
warranted. If something is unclear, stop and name what's confusing.

**2. Simplicity first.** The minimum code that solves the problem, nothing speculative. No
features beyond what was asked, no abstractions for single-use code, no "flexibility" or
configurability that wasn't requested, no error handling for impossible scenarios. If you
wrote 200 lines and it could be 50, rewrite it. Would a senior engineer call this
overcomplicated? Then simplify. (Corollary here: a new knob is a change to `src/config.py`
*and* `.env.example` — don't add one unless it was asked for.)

**3. Surgical changes.** Touch only what you must. Don't "improve" adjacent code, comments,
or formatting; don't refactor what isn't broken; match existing style even if you'd do it
differently. If you spot unrelated dead code, mention it — don't delete it. Do remove
imports/variables/functions that *your* changes orphaned. The test: every changed line traces
directly to the request.

**4. Goal-driven execution.** Define success criteria, then loop until verified. Turn tasks
into verifiable goals ("fix the bug" → "reproduce it, then show the reproduction no longer
fires"). For multi-step work, state a brief plan as `step → verify: check`. With no test
suite here, the verification bar is concrete and stated below: the app still boots and
`python -m py_compile src/**/*.py` passes — plus, for retrieval or ingest changes, an actual
run (`python examples/quickstart.py`, or a `/api/ask` against a seeded index).

## Git workflow

- **New branch, always.** Branch off `main` before making changes — never implement directly
  on `main`. Name it `<type>/<short-kebab-summary>`, using the same types as commit messages:
  `feat/` (new feature), `fix/` (bug fix), `docs/`, `refactor/`, `perf/`, `chore/` (build, CI,
  deps, config). E.g. `feat/transcript-rerank`, `fix/ytdlp-cookie-refresh`.
- **Small, scoped commits.** Don't bundle the work into one commit. Split it into small,
  logically scoped commits — one concern per commit, a clear message per commit.
- **Commit progressively, not at the end.** Commit each logical chunk of work as you finish
  it, rather than accumulating changes and splitting them into small commits only at the end.
- **No `Co-Authored-By` trailer.** Never append `Co-Authored-By: Claude` (or any similar
  trailer) to a commit message, and never put a co-author or "generated with" line in a PR
  description. This holds even if a plan document, template, or default instruction says to
  add one.

## What this is

MomentSearch — multimodal video RAG. Users upload videos, paste YouTube URLs, register PDF
research papers by URL, or register PDF/PPTX slide decks (by URL or upload); background workers
sample keyframes (videos), parse+chunk pages (papers), or convert+render+caption slides (decks),
embed them, and index them per-user in Qdrant. The manifest holds all three kinds of source item,
told apart by a `kind` column (`video` | `paper` | `deck`). `/api/ask` retrieves the matching
moments and has a vision LLM write a cited answer (or abstain).

## Commands

Requires Python 3.11+ and FFmpeg (plus `node` or `deno` for YouTube — yt-dlp 2025+ needs a JS runtime).

```bash
# Full stack (clip + seed gate + api + worker)
cp .env.example .env    # DATABASE_URL + PREFECT_API_URL/KEY are the only truly required knobs
docker compose up --build          # http://localhost:8000

# Bare processes — separate terminals, all `src.`-module entrypoints
uvicorn src.app:app --reload --port 8000   # API + UI
python -m src.worker                       # ingest worker (also runs the WFQ dispatcher)
uvicorn src.clip_service:app --port 8001   # CLIP service (or leave CLIP_SERVICE_URL empty)
python -m src.seed                         # one-shot: index the 4 sample talks, then exit

python examples/quickstart.py              # in-process seed + terminal queries, no services
docker compose logs -f seed                # first-run seeding takes minutes (model download)
```

There is **no test suite and no linter config**. The verification bar from CONTRIBUTING.md is:
the app still boots and `python -m py_compile src/**/*.py` passes.

Deploy: `fly deploy --ha=false` (see [DEPLOYMENT.md](DEPLOYMENT.md)); CI auto-deploys on push to `dev`.

## Architecture

**One Docker image, four entrypoints** (the command selects which): `src/app.py` (API+UI),
`src/worker.py` (Prefect flow worker), `src/clip_service.py` (warm CLIP model), `src/seed.py`
(one-shot sample gate). All Python lives under `src/`; the repo root is build/config/docs only.

Design rule: **stateful = rented managed service, stateless = this repo**. Nothing durable is
ever on local disk (except `STORAGE_PROVIDER=local` dev mode). Postgres (Neon) holds the video
manifest and per-user LLM rows; Qdrant holds vectors; object storage holds raw videos and frame
thumbnails; Prefect Cloud is the queue.

### Write path (async, `202` immediately)

presign → browser PUTs to bucket → register → row goes `pending` in Postgres →
`src/dispatcher.py` (WFQ, round-robin **across users**, ≤ `DISPATCH_MAX_INFLIGHT`) admits it →
Prefect run → `src/ingest/pipeline.py` flow: fetch → sample → embed-index → transcript.

The dispatcher runs *inside the worker process*, not the API. The API only calls
`src/jobs.py::run_deployment`. Set `ENABLE_FAIR_DISPATCH=false` for plain FIFO.

A paper (`kind:"paper"`) or a deck (`kind:"deck"`) branches before fetch → sample → embed →
transcript: `t_ingest_paper` / `t_ingest_deck` in `src/ingest/pipeline.py` replace that pipeline
entirely. A deck's stages are `fetching` (acquire, hash, PPTX → PDF via LibreOffice), `sampling`
(render each slide to JPEG via `src/ingest/deck.py`, upload under the item's frame prefix), and
`embedding` (CLIP-embed the slide images + bge-embed slide text/captions).

### Read path (`src/rag/search.py`)

`moments_text` carries both transcript chunks (video captions) and paper chunks — a paper hit is
told apart by its `kind:"paper"` payload field, absent on transcript chunks.

Both branches **always** run in parallel — there is deliberately no query router:

1. **visual** — CLIP text-embed → Qdrant `moments`; **text** — bge/OpenAI query-embed → Qdrant `moments_text` (YouTube captions only).
2. `_fuse()` — RRF (`1/(RRF_K+rank)`) per branch, bucket hits within `FUSION_WINDOW_S` of each other in the same video into one "moment", keep only the **best hit per modality** per window, ×`CROSS_MODAL_BOOST` when both modalities agree.
3. `_rebalance()` — divides each moment's fused score by the ceiling its source *kind* could attain given the branches it reached in this result set (observed, not a per-kind table), so a paper or a deck isn't structurally outranked by a video purely for scoring on more branches; orders by that adjusted score. Runs between `_fuse()` and the per-document cap.
4. **Gate 1** — abstain with no LLM call when *neither* raw per-branch best clears its threshold. Uses raw cosines, never the RRF (or rebalanced) score (RRF values are tiny by construction).
5. Vision LLM sees frame + transcript excerpt per moment; `_validate_citations` strips invented `[n]`.

## Invariants to preserve

- **Retrieval must stay keyless.** CLIP and bge run locally with no API key. Never make search require an LLM/embeddings key — the LLM is only for the final answer, and `_fallback_answer` covers the no-LLM case.
- **Multi-tenancy is everywhere.** Every bucket key (`uploads/{user}/`, `frames/{user}/{video}/`), every Postgres row, and every Qdrant point is `user_id`-tagged, and every search/upsert/delete is `user_id`-filtered. One shared Qdrant collection with a tenant payload index, never collection-per-user. Tenant comes from the `X-User-Id` header.
- **The server picks storage keys, never the client**; register re-verifies the prefix and HEADs the object.
- **Qdrant point IDs are `uuid5("{video_id}:{frame_idx}")`** — deterministic so re-runs overwrite instead of duplicating. Payloads stay trimmed to filter/display fields; titles/URLs join from Postgres at answer time.
- **A deck slide's image reuses the video frame key layout**: `frames/{user}/{item}/{slide:06d}.jpg` (`storage.frame_key`), with the 1-based slide number as the index — so a slide's thumbnail is derivable from its slide number alone, with no extra lookup, and delete/retry purge it for free. A deck's normalized PDF lives at `frames/{user}/{item}/source.pdf` (`storage.deck_pdf_key`) under the same prefix, so it's purged by the same sweep; the manifest's `pdf_key` column records which of three storage states a deck is in (converted PDF stored here, original upload reused in place, or NULL for a URL-registered PDF whose origin URL is itself the link).
- **`embed_version` / `TEXT_EMBED_VERSION` are stamped on every point** so a model upgrade can re-embed in the background.
- **Text-branch model and dim must match between indexing and querying.** Switching `TEXT_EMBED_PROVIDER` changes the vector dim → the transcript collection must be re-seeded.
- **The transcript branch is best-effort.** No captions, uploads, or any failure → visual-only; it must never fail the flow. It runs *after* embed-index, whose `delete_video` clears both collections.
- **All env knobs live in `src/config.py`** (documented inline) and are mirrored in `.env.example`. Don't read `os.getenv` elsewhere.
- **Heavy work never runs in the API process.** It schedules Prefect runs and returns.
- **Frontend is a single `ui/index.html` with no build step.** Keep it that way.
- `src/db.py::pool()` is process-local by design — Prefect forks flow subprocesses and a child must not reuse the parent's SSL connections.

## Gotchas

- The **seed gate** is wired via compose `depends_on` and Fly's `release_command`. A bare `docker run` of the image skips seeding entirely.
- Embedded local Qdrant (`QDRANT_URL` empty) can't be shared by API and worker concurrently — single-process dev only.
- Torch is installed CPU-only in the Dockerfile; the default Linux wheel drags in ~6GB of unused CUDA.
- `embeddings.py` imports torch lazily so remote-mode (`CLIP_SERVICE_URL` set) processes never load it. Keep those imports inside functions.
- YouTube ingest breaks regularly — keep `yt-dlp` current; cookies via `YT_COOKIES_FILE` / `YT_COOKIES_B64` are the fix that works from any IP.
- User-supplied `base_url`s (bring-your-own-model, `PUT /api/llm`) make the API box call user-chosen hosts. Backend-only; not exposed in the UI.
