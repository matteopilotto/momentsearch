# Implementation Plan: Slide Decks as a Third Source Type

**Branch**: `002-slide-deck-source` (working branch: `feat/slide-deck-source`) | **Date**: 2026-07-28 | **Spec**: [spec.md](./spec.md)

**Input**: Feature specification from `specs/002-slide-deck-source/spec.md`

## Summary

Decks become a third `kind` value on the existing `ms_videos` manifest and the first source type
that writes to **both** Qdrant collections. Registration reuses `POST /api/videos` with
`kind: "deck"`, accepting either an `http(s)` URL or the existing presign → PUT → register upload
flow; the row goes `pending` and the *existing* WFQ dispatcher admits it through the *existing*
Prefect deployment. Inside the flow a `kind == "deck"` branch replaces fetch→sample→embed with:
acquire → hash → (PPTX → PDF via LibreOffice) → parse slide text → render each slide to JPEG →
upload under the item's existing frame prefix → caption sparse slides (best-effort) → CLIP-embed
the images into `moments` and bge-embed the text into `moments_text`.

Three-quarters of the work is reuse, and the plan is deliberately shaped that way:
`paper.parse_pages()` supplies the encrypted / zero-slide / **500-limit** guards unchanged (R-003),
`paper.chunk_pages()` supplies chunking (R-004), `storage.frame_key()` supplies durable,
slide-addressable images and — for free — purge-on-delete and purge-on-re-run (R-005), and
`vector_store` needs no new function at all. Two genuinely new pieces exist: `pypdfium2` for
rendering (R-001) and LibreOffice for PPTX normalization (R-002).

The consequences the spec calls out land in one place each:

- **Slide-distinct citations + one kind-aware rule (FR-027/FR-028)** — `_fuse()`'s `is_paper`
  conditional becomes a single `locator` key: `page` for a paper, `slide` for a deck, `None` for a
  video. The video arm of the predicate survives character-for-character, which is what makes
  SC-009 hold. `_cap_per_paper` generalizes on the same axis into `_cap_per_document` (D-008).
- **No cross-modal boost for a deck (FR-032/D-009)** — one guard, not a rule: the boost applies
  only when `locator is None`. That is a no-op for videos (unchanged) and for papers (which never
  produce a frame hit), and it permanently denies the boost to decks.
- **Thumbnail without hydration (FR-035/D-015)** — the slide image is stored *at* its slide number,
  so a text-only hit computes its thumbnail arithmetically. No post-fusion lookup exists.
- **Caption honesty (FR-025/D-006)** — the mark lives in the indexed text
  (`"Slide image description (generated): "`), so it survives into the card, the modal, the LLM
  prompt, and `_fallback_answer` with zero per-site plumbing.

User Story 4 (fair scheduling) requires **zero new code** — the payoff of D-001/D-011, exactly as
in feature 001. It is verification work.

## Technical Context

**Language/Version**: Python 3.11+

**Primary Dependencies**: FastAPI + uvicorn (API), Prefect 3 (queue/flows), psycopg 3 (Neon
Postgres), qdrant-client, fastembed (bge-small-en-v1.5, 384-dim, CPU, keyless), sentence-transformers
(CLIP), pypdf (reused for slide text). **One new Python dependency: `pypdfium2`** (slide → JPEG,
R-001). **One new system dependency: `libreoffice-impress`** in the worker image (PPTX → PDF,
R-002).

**Storage**: Postgres `ms_videos` (manifest — **no DDL change**, `kind` already exists); Qdrant
`moments` (slide images beside video keyframes) and `moments_text` (slide text + captions beside
transcript and paper chunks); object storage `frames/{user}/{item}/{slide:06d}.jpg` — the existing
prefix, now durably holding slide images (D-013).

**Testing**: No test suite and no linter in this repo (constitution → Quality Gates). Verification
is: app boots + `python -m py_compile src/**/*.py` + an actual run of
[quickstart.md](./quickstart.md), with observed output recorded — SC-009's before/after citation
diff being the one that must be captured *before* implementation starts.

**Target Platform**: Linux container (one image, four entrypoints); deployed on Fly.io.

**Project Type**: Multi-tenant web service + Prefect worker, single `src/` package.

**Performance Goals**: Register acknowledged < 1s regardless of deck size (SC-001) — trivially met,
registration is one INSERT. A 40-slide deck (convert + render + embed) completes well inside the
flow's existing 3600s timeout; the 500-slide ceiling bounds the worst case.

**Constraints**: Retrieval stays keyless — CLIP and bge do all deck retrieval, captioning is the
only LLM touchpoint and is optional (FR-020/SC-007). **No new env knob**: 500 slides, ≤3
citations/document, 1024 px render, 120-char sparse threshold, 20 captions/deck are module
constants (FR-011/FR-024/D-012). No new route, no new status value, no new arrival mode, no third
collection, no new payload index. Video- and paper-only retrieval byte-identical before/after
(FR-039/SC-009).

**Scale/Scope**: ~8 source files touched, 1 new module (`src/ingest/deck.py`), 1 new Python
dependency, 1 new system package, **zero** DDL, ~1 small UI branch. No new services, endpoints, or
deployments.

**Accepted costs, recorded** (from D-001/D-004 and R-002): deck rows carry video-shaped column
names (`ms_videos`, `frame_count` = slide count); `libreoffice-impress` adds ~400–600 MB to the
image and a one-off first-conversion delay; PPTX speaker notes are not indexed.

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

**Initial evaluation (pre-Phase 0)** — all gates pass; no Complexity Tracking entries needed.

- [x] **I. Simplicity First** — One new module, one new dependency, one system package, **zero** new
      columns, endpoints, statuses, collections, indexes, and env knobs. Every number the spec
      mandates as fixed is a module constant precisely *because* it must not become a knob, so
      `src/config.py` gains only a widened `ALLOWED_UPLOAD_TYPES` tuple (a module constant, not an
      env var — `.env.example` is untouched) and `.env.example` is not modified at all. Four
      pieces of deck behaviour are *reused* rather than written: page guards, chunking, image key
      layout, and the whole delete path. A separate `ms-ingest-deck` Prefect deployment and a
      `slides/` key prefix were both rejected as unrequested surface area (R-005).
- [x] **II. Surgical Changes** — Every touched line traces to an FR. `_fuse()`'s video predicate is
      preserved character-for-character behind a renamed guard (R-010); `CROSS_MODAL_BOOST`,
      `FUSION_WINDOW_S`, both confidence thresholds, `wfq_claim`, `count_inflight`,
      `dispatcher.py`, `db.py`, and `paper.py` are **not modified at all**. `ms_videos` is not
      renamed (D-001, Out of Scope).
- [x] **III. Retrieval Stays Keyless (NON-NEGOTIABLE)** — `pypdfium2` and LibreOffice are local and
      keyless; slide images go through the same local CLIP as video frames and slide text through
      the same `embed_docs()` whose default provider is bge-via-fastembed. Captioning is the *only*
      LLM touchpoint and is best-effort by construction: no key ⇒ no captions ⇒ still `indexed`,
      still retrievable, still citable (FR-020/FR-023/SC-007). `_fallback_answer` covers a
      deck-only library via the same `_where()` extension pattern feature 001 used for pages.
- [x] **IV. Multi-Tenancy Everywhere (NON-NEGOTIABLE)** — Deck rows carry `user_id`; every point in
      *both* collections carries `user_id` and is written/searched/deleted through the existing
      `_user_filter`-based helpers; every slide image lives under `frames/{user_id}/{item}/`. The
      server mints the deck id (`dk_<uuid>`) or reuses the presigned `up_<uuid>`; the client never
      supplies a storage key, and register re-verifies the prefix and HEADs the object. One shared
      collection per modality with the tenant payload index, unchanged.
- [x] **V. Heavy Work Stays Out of the API Process** — `POST /api/videos` with `kind: "deck"` does
      what the paper path does: validate, `upsert_pending`, return 202. No fetch, no conversion, no
      render, no `pypdfium2` import in the API process — that import lives inside functions in
      `src/ingest/deck.py`, which only the worker imports (the same lazy-import discipline
      `embeddings.py` uses for torch).

**Post-Phase 1 re-evaluation**: re-checked against [research.md](./research.md),
[data-model.md](./data-model.md), [contracts/](./contracts/), and [quickstart.md](./quickstart.md)
— **all five gates still pass**; no design decision introduced a violation. Four points worth
recording:

- **The `_fuse()` generalization is the one place the design deliberately rewrites working code**,
  and it does so because FR-028 explicitly requires one kind-aware rule instead of a parallel deck
  branch. Feature 001's plan recorded the *opposite* choice (keep the video predicate un-abstracted)
  under Principles I/II; this feature's spec overrides that, so the mitigation is mechanical rather
  than architectural: the video arm keeps its exact expression, and SC-009's before/after citation
  diff is the gate that proves it (quickstart §7). This is not a Complexity Tracking violation —
  it is a requirement, discharged minimally.
- **A UI change is in scope.** SC-005 is measured on what the user sees, and a `kind:"deck"`
  citation falls through today's `isPaper` test into the video branch, which would render a
  timestamp and a player. The change is two kind-aware branches at the two sites that already test
  for papers (R-015). The Out of Scope entry excludes UI work *beyond* citation rendering; this is
  citation rendering.
- **`ALLOWED_UPLOAD_TYPES` widening** lets a caller presign a PDF and register it as a `video`. It
  then fails at ffmpeg with a clear error, exactly as any non-video upload does today — not a new
  hole, and closing it would mean teaching `/presign` about `kind`, which is unrequested surface
  area.
- **Reusing `frame_count` for a deck's slide count** and `idx` for its slide number is the D-001
  accepted cost applied consistently, as feature 001 did for chunk counts. Recorded in
  [data-model.md](./data-model.md) §1.

## Project Structure

### Documentation (this feature)

```text
specs/002-slide-deck-source/
├── plan.md                     # This file
├── research.md                 # Phase 0 — R-001..R-016, every unknown resolved
├── data-model.md               # Phase 1 — manifest kind, both payload shapes, citation, transitions
├── quickstart.md               # Phase 1 — the runnable acceptance walkthrough (SC-001..SC-017)
├── contracts/
│   ├── http-api.md             # presign / register / list / status / retry / delete / ask deltas
│   └── vector-payloads.md      # moments + moments_text payload contracts for deck points
├── spec.md                     # (existing)
└── tasks.md                    # Phase 2 — created by /speckit-tasks, NOT by this command
```

### Source Code (repository root)

```text
src/
├── api/
│   └── videos.py               # CHANGED  kind="deck" register branch (url | upload); presign 415 message
├── ingest/
│   ├── deck.py                 # NEW      fetch(pdf|pptx) → convert → parse → render → caption
│   ├── paper.py                # UNCHANGED — parse_pages()/chunk_pages() reused as-is
│   └── pipeline.py             # CHANGED  t_ingest_deck task + kind=="deck" branch in the flow
├── rag/
│   └── search.py               # CHANGED  locator-keyed _fuse(), _cap_per_document(),
│                               #          deck citation shape, _where()/_build_moments() for slides
├── llm.py                      # CHANGED  _label(): "slide N of <title>" (never a timestamp)
├── config.py                   # CHANGED  ALLOWED_UPLOAD_TYPES widened (module constant, no env knob)
├── db.py                       # UNCHANGED — kind column already exists, no DDL
├── dispatcher.py               # UNCHANGED — fair scheduling works for decks for free
├── storage.py                  # UNCHANGED — frame_key/frame_prefix reused for slide images
└── rag/vector_store.py         # UNCHANGED — upsert_frames/upsert_chunks/delete_video suffice

ui/index.html                   # CHANGED  deck branch in renderSources() + playCitation()
Dockerfile                      # CHANGED  + libreoffice-impress
requirements.txt                # CHANGED  + pypdfium2
```

**Structure Decision**: The existing single-`src/`-package layout is kept unchanged — one image,
four entrypoints. Decks add one worker-only module (`src/ingest/deck.py`) alongside
`src/ingest/paper.py`, mirroring how feature 001 landed. No new directory, service, or deployment.
`.env.example` is deliberately **not** in the change set: this feature introduces no env knob.

## Complexity Tracking

> **Fill ONLY if Constitution Check has violations that must be justified**

No violations. All five gates pass at both checkpoints; the table is intentionally empty.
