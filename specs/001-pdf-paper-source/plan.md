# Implementation Plan: PDF Research Papers as a Second Source Type

**Branch**: `001-pdf-paper-source` (working branch: `feat/pdf-paper-source`) | **Date**: 2026-07-26 | **Spec**: [spec.md](./spec.md)

**Input**: Feature specification from `specs/001-pdf-paper-source/spec.md`

## Summary

Papers become a second `kind` of row in the existing `ms_videos` manifest and a second producer of
points in the existing `moments_text` Qdrant collection. Registration reuses `POST /api/videos`
with a new `kind: "paper"` field; the row goes `pending` and the *existing* WFQ dispatcher admits
it through the *existing* Prefect deployment. Inside the flow, a `kind == "paper"` branch replaces
fetch→sample→embed with fetch→parse→embed: download the PDF to worker scratch over stdlib
`urllib`, extract per-page text with `pypdf`, chunk *within* each page, embed with the same
`embed_docs()` the transcript branch uses, and upsert with a `page` and `kind` payload. Nothing
durable is written for a paper beyond its manifest row and its chunks.

The two consequences the spec calls out land in one file each:

- **Page-distinct citations** — `_fuse()` currently buckets by `(video_id, ±FUSION_WINDOW_S)`,
  which collapses an entire paper into one citation because paper hits carry no time. The window
  key becomes *conditional*: papers bucket by `(video_id, page)`, videos keep the time window
  untouched. Plus a fixed 3-citations-per-paper cap applied after the sort.
- **Ranking fairness** — no code. `CROSS_MODAL_BOOST` stays exactly as-is (FR-021). What is
  implemented instead is the *visibility* guarantee (FR-022), which already holds for free:
  `best_text` is taken from the top text hit regardless of kind, so a paper-only library clears
  Gate 1 and does not abstain.

Story 3 (fair scheduling) requires **zero new code** — that is the whole payoff of C-001. It is
verification work, not implementation work.

## Technical Context

**Language/Version**: Python 3.11+

**Primary Dependencies**: FastAPI + uvicorn (API), Prefect 3 (queue/flows), psycopg 3 (Neon
Postgres), qdrant-client, fastembed (bge-small-en-v1.5, 384-dim, CPU, keyless), sentence-transformers
(CLIP — untouched by this feature). **One new dependency: `pypdf`** (see research.md R-001).

**Storage**: Postgres `ms_videos` (manifest, + new `kind` column); Qdrant `moments_text`
(paper chunks share it with transcript chunks); object storage — **not used by papers at all**
(FR-027: bytes are fetched to worker scratch, hashed, parsed, discarded).

**Testing**: No test suite and no linter in this repo (constitution "Quality Gates"). Verification
is: app boots + `python -m py_compile src/**/*.py` + an actual run of the scenarios in
[quickstart.md](./quickstart.md), with observed output recorded.

**Target Platform**: Linux container (one image, four entrypoints); deployed on Fly.io.

**Project Type**: Multi-tenant web service + Prefect worker, single `src/` package.

**Performance Goals**: Register acknowledged < 1s regardless of document size (SC-001) — trivially
met, registration is one INSERT. Parse+embed of a 40-page paper completes well inside the flow's
existing 3600s timeout.

**Constraints**: Retrieval stays keyless (bge local). No new env knob — the 500-page ceiling and
the 3-citations-per-paper cap are hard-coded constants (FR-006a, FR-015a). No new API route family
(C-005). No third Qdrant collection and no third fusion branch (C-003/FR-009). Video-only
retrieval byte-identical before/after (FR-020/SC-009).

**Scale/Scope**: ~9 source files touched, 1 new module (`src/ingest/paper.py`), 1 new dependency,
1 idempotent DDL statement, 1 small UI render branch. No new services, endpoints, or deployments.

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

**Initial evaluation (pre-Phase 0)** — all gates pass; no Complexity Tracking entries needed.

- [x] **I. Simplicity First** — One new module, one new dependency, one new column, zero new
      endpoints, zero new env knobs. The two magic numbers the spec mandates (500 pages, 3
      citations/paper) are module constants precisely *because* they must not become knobs — so
      `src/config.py` and `.env.example` are untouched except for one clarifying comment (see
      research.md R-006). A separate `ms-ingest-paper` Prefect deployment was rejected as
      unrequested surface area.
- [x] **II. Surgical Changes** — Every touched line traces to an FR. The video path is changed
      only where a conditional guard is added; `CROSS_MODAL_BOOST`, both confidence thresholds,
      `FUSION_WINDOW_S`, `wfq_claim`, and `count_inflight` are not modified at all. `ms_videos`
      is not renamed (C-001, Out of Scope).
- [x] **III. Retrieval Stays Keyless (NON-NEGOTIABLE)** — `pypdf` is pure-Python and local;
      paper chunks go through the same `embed_docs()`/`embed_query()` pair whose default provider
      is bge-via-fastembed with no key (FR-012/SC-012). `_fallback_answer` is extended to describe
      a paper page so the no-LLM path still works for a paper-only library.
- [x] **IV. Multi-Tenancy Everywhere (NON-NEGOTIABLE)** — Paper rows carry `user_id` like every
      other row; every chunk payload carries `user_id` and is written/searched/deleted through the
      existing `_user_filter`-based helpers. The server mints the paper id (`pp_<uuid>`); the
      client supplies only a URL and never a storage key — and for papers there is no storage key
      at all (FR-027). One shared collection, tenant payload index, unchanged.
- [x] **V. Heavy Work Stays Out of the API Process** — `POST /api/videos` with `kind: "paper"`
      does exactly what the YouTube path does: validate, `upsert_pending`, return 202. No fetch,
      no `pypdf` import in the API process (the import lives inside `src/ingest/paper.py`, which
      only the worker imports).

**Post-Phase 1 re-evaluation**: re-checked against [data-model.md](./data-model.md),
[contracts/](./contracts/), and [quickstart.md](./quickstart.md) — **all five gates still pass**,
no design decision introduced a violation. Two points worth recording:

- The Phase 1 design of `_fuse()` keeps the video branch on its *exact* current predicate rather
  than generalizing both kinds into one "grouping key" abstraction. The generalized version is
  prettier and was rejected under Principle I/II: it would rewrite lines that no FR asks to change
  and would put SC-009 (identical citations, identical order) at risk for aesthetics.
- Reusing the `frame_count` column for a paper's chunk count (rather than adding `chunk_count`)
  is the C-001 "accepted cost" applied consistently. Recorded in data-model.md.

## Project Structure

### Documentation (this feature)

```text
specs/001-pdf-paper-source/
├── plan.md              # This file
├── research.md          # Phase 0 — library, transport, chunking, fusion-shape decisions
├── data-model.md        # Phase 1 — ms_videos.kind, paper chunk payload, citation shape
├── quickstart.md        # Phase 1 — the runnable acceptance walkthrough (SC-001..SC-012)
├── contracts/
│   ├── http-api.md      # register / list / status / retry / delete / ask deltas
│   └── vector-payloads.md  # moments_text payload contract for paper chunks
├── checklists/
│   └── requirements.md  # (existing)
└── tasks.md             # Phase 2 — created by /speckit-tasks, NOT by this command
```

### Source Code (repository root)

```text
src/
├── config.py            # UNCHANGED except one comment: papers need ENABLE_TRANSCRIPT (edge case)
├── db.py                # + kind column DDL, kind in upsert_pending  [FR-003]
├── dispatcher.py        # UNCHANGED — the C-001 payoff             [FR-023/024/025]
├── jobs.py              # UNCHANGED — same deployment
├── llm.py               # _label(): "page N" instead of "@ 00:00"  [FR-017]
├── worker.py            # UNCHANGED
├── api/
│   ├── videos.py        # + kind on register, + kind in _PUBLIC_FIELDS  [FR-001/001a/004]
│   └── search.py        # UNCHANGED
├── ingest/
│   ├── paper.py         # NEW — fetch_pdf / parse_pages / chunk_pages / derive_title
│   └── pipeline.py      # + t_ingest_paper task, + kind branch in the flow  [FR-007/010/011]
└── rag/
    ├── search.py        # _fuse() page bucketing, per-paper cap, paper citation shape,
    │                    #   _build_moments page, _fallback_answer  [FR-014/015/015a/016]
    └── vector_store.py  # UNCHANGED — upsert_chunks/search_text/delete_video already fit

ui/index.html            # citation card + modal: page label, no thumb/timestamp  [FR-016, US2-AS5]
requirements.txt         # + pypdf
```

**Structure Decision**: Single existing `src/` package, no new top-level directories. The one new
file, `src/ingest/paper.py`, sits beside `src/ingest/transcript.py` and deliberately mirrors its
shape (a fetch function, a parse function, a chunk function, all pure and worker-only) — that is
the closest existing analogue to "acquire an external artifact and turn it into embeddable text
chunks with an attribution field". No tests directory exists and none is created.

## Complexity Tracking

> No Constitution Check violations. Table intentionally empty.

| Violation | Why Needed | Simpler Alternative Rejected Because |
|-----------|------------|--------------------------------------|
| *(none)*  | —          | —                                    |
