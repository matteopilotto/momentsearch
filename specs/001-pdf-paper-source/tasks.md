---
description: "Task list for PDF Research Papers as a Second Source Type"
---

# Tasks: PDF Research Papers as a Second Source Type

**Input**: Design documents from `/specs/001-pdf-paper-source/`

**Prerequisites**: [plan.md](./plan.md), [spec.md](./spec.md), [research.md](./research.md), [data-model.md](./data-model.md), [contracts/](./contracts/), [quickstart.md](./quickstart.md)

**Tests**: This repo has **no test suite and no linter** (constitution "Quality Gates"), and the
spec explicitly sets the verification bar as "an actual run with the observed output recorded".
**No test tasks are generated.** Verification tasks reference [quickstart.md](./quickstart.md)
scenarios instead, and every phase ends with the two gates: app boots +
`python -m py_compile src/**/*.py`.

**Organization**: Tasks are grouped by user story so each can be implemented and demonstrated
independently.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: Which user story this task belongs to (US1, US2, US3)
- Exact file paths are in every task description

## Path Conventions

Single existing `src/` package at the repository root (plan.md "Structure Decision"). No new
top-level directories, no `tests/` directory. One new file: `src/ingest/paper.py`.

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Add the one new dependency and the one documentation-only config note. No behaviour
changes here.

- [ ] T001 Add `pypdf>=5.0` to [requirements.txt](../../requirements.txt) under a new `# PDF papers (text extraction)` comment block, matching the file's existing loose-lower-bound style (research.md R-001)
- [ ] T002 [P] Add a clarifying comment to the `ENABLE_TRANSCRIPT` block in [src/config.py](../../src/config.py) stating that paper retrieval depends on it (papers index but are unsearchable when false), and mirror the same note on the `ENABLE_TRANSCRIPT` line in [.env.example](../../.env.example) — **comment only, no new knob** (research.md R-006, FR-006a/FR-015a)
- [ ] T003 Rebuild the image / reinstall deps so `pypdf` is importable in the worker: `docker compose build` (or `pip install -r requirements.txt` for bare-process dev)

**Checkpoint**: `python -c "import pypdf"` succeeds in the worker environment; `git diff src/config.py .env.example` shows comment lines only.

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: The `kind` column — every user story reads or writes it. Nothing else can proceed
until a paper row can exist and be told apart from a video row.

**⚠️ CRITICAL**: No user story work can begin until this phase is complete.

- [ ] T004 Append `ALTER TABLE ms_videos ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'video';` to the `SCHEMA` string in [src/db.py](../../src/db.py#L37) so `init_schema()` applies it idempotently on every boot — the `DEFAULT 'video'` is what backfills pre-feature rows with no migration (FR-003, data-model.md §1)
- [ ] T005 Add `kind` to the INSERT column list and `VALUES` of `upsert_pending()` in [src/db.py](../../src/db.py#L78), defaulting to `'video'` when the caller omits it, and **leave the `ON CONFLICT` branch untouched** — an item never changes kind (data-model.md §1 "Functions in src/db.py")
- [ ] T006 Verify by inspection that `set_status`, `get_video`, `list_videos`, `videos_by_ids`, `find_duplicate`, `delete_video`, `count_inflight`, and `wfq_claim` in [src/db.py](../../src/db.py) need **no change** (all `SELECT *` or kind-blind); record the confirmation in the commit message rather than editing them (data-model.md §1, research.md R-008)

**Checkpoint**: Boot the API once; `SELECT kind, count(*) FROM ms_videos GROUP BY kind` returns every existing row as `video`. Foundation ready — US1 and US2 can now proceed.

---

## Phase 3: User Story 1 - Register a paper and watch it become searchable (Priority: P1) 🎯 MVP

**Goal**: An operator registers a PDF by URL with the admin token, gets `202 {"video_id":"pp_…","status":"pending"}` in under a second with nothing fetched, and the existing worker fetches, parses, chunks, embeds, and indexes it — observable through the same status/list/retry/delete endpoints as videos.

**Independent Test**: Register one paper URL with the admin token and `X-User-Id`, confirm the immediate `202` carries `pending` (and that a deliberately dead URL returns the same `202` just as fast, proving nothing was fetched), then poll `GET /api/videos/{id}` until `indexed` with a non-null `title` and a non-zero `frame_count` (= chunks). [quickstart.md](./quickstart.md) Scenario 1 and Scenario 8.

### Implementation for User Story 1

- [ ] T007 [P] [US1] Create [src/ingest/paper.py](../../src/ingest/paper.py) with the module constants `MAX_PAGES = 500`, `CHUNK_CHARS = 1000`, `MIN_CHUNK_CHARS = 120` — hard-coded constants, **never env knobs** (FR-006a, research.md R-003/R-005) — and keep the `pypdf` import inside the functions so the API process never loads it (plan.md Constitution Check V)
- [ ] T008 [US1] Implement `fetch_pdf(url, dest_dir) -> (path, sha256)` in [src/ingest/paper.py](../../src/ingest/paper.py) using stdlib `urllib.request` streamed in chunks with an explicit `User-Agent` and timeout; validate in order — non-2xx → `unreachable source: HTTP <code>`, `Content-Type` not `application/pdf`/`application/octet-stream` → `not a PDF: content-type <ct>` **before downloading the body**, then the first 5 bytes must be `%PDF-` → `not a PDF` (research.md R-002, FR-006)
- [ ] T009 [US1] Implement `parse_pages(path) -> list[str]` in [src/ingest/paper.py](../../src/ingest/paper.py): open with `PdfReader`, raise `PDF is encrypted or permission-restricted` on `reader.is_encrypted`, `PDF has no pages` on zero pages, and `PDF has N pages; the limit is 500` on `len(reader.pages) > MAX_PAGES` **before extracting any text**, then return one entry per page via `page.extract_text()` (FR-006/FR-006a, data-model.md §1 failure table)
- [ ] T010 [US1] Implement `chunk_pages(pages) -> list[dict]` in [src/ingest/paper.py](../../src/ingest/paper.py): chunk **within a page only, never across pages**, accumulating ~`CHUNK_CHARS` breaking on paragraph then sentence boundaries, folding a trailing fragment shorter than `MIN_CHUNK_CHARS` into the previous chunk, no overlap; each chunk carries its 1-based physical `page` (FR-008/FR-014, research.md R-003)
- [ ] T011 [US1] Implement `derive_title(path, url) -> str` in [src/ingest/paper.py](../../src/ingest/paper.py): PDF metadata `/Title` (rejected when blank or a filename artefact) → first non-empty line of page 1 → the URL's filename stem (FR-001a, research.md R-007)
- [ ] T012 [US1] Extend `RegisterRequest` and `register()` in [src/api/videos.py](../../src/api/videos.py#L118) with an optional `kind` field defaulting to `"video"`; for `kind == "paper"` validate in order — unknown kind → 400, missing/non-`http(s)` `url` → 400 "a paper requires an http(s) url", any supplied `video_id`/`key` → 400 (no client-supplied storage key exists for a paper, FR-027) — then mint `pp_<uuid4-hex-10>`, `source="pdf_url"`, `storage_key=None`, pass the operator's `title` through unchanged, `upsert_pending`, and return `202 {"video_id","status":"pending"}`. **Do not fetch, HEAD, or sniff the URL** (FR-001/FR-002/SC-001, contracts/http-api.md)
- [ ] T013 [US1] Add `"kind"` to `_PUBLIC_FIELDS` in [src/api/videos.py](../../src/api/videos.py#L154) so list and status expose it on every item; change nothing else in `_public()` (FR-004, contracts/http-api.md)
- [ ] T014 [US1] Add a `t_ingest_paper` Prefect task to [src/ingest/pipeline.py](../../src/ingest/pipeline.py) that: sets `fetching`, calls `paper.fetch_pdf` to `tempfile.gettempdir()/momentsearch/`, writes `source_hash` and checks `db.find_duplicate` → `skipped` with `duplicate of <id>`, sets `embedding`, calls `parse_pages`/`chunk_pages`, raises `no extractable text (scanned or image-only PDF?)` when every page extracts empty, calls `vector_store.delete_video(user_id, paper_id)` **before** upserting to clear a stale tail, embeds with the same `embed_docs()` the transcript branch uses, and upserts via the existing `vector_store.upsert_chunks()` with payload `{user_id, video_id, modality:"text", kind:"paper", page, text, embed_version: TEXT_EMBED_VERSION}` (FR-007/010/011/012, contracts/vector-payloads.md)
- [ ] T015 [US1] Set the derived title from `t_ingest_paper` in [src/ingest/pipeline.py](../../src/ingest/pipeline.py) **only when the row's `title` is empty** — `db.set_status` writes `title = COALESCE(%s, title)` and would otherwise overwrite an operator-supplied title (FR-001a, research.md R-007's flagged hazard)
- [ ] T016 [US1] Branch the `ingest_video` flow in [src/ingest/pipeline.py](../../src/ingest/pipeline.py#L158) on `row["kind"] == "paper"` to run `t_ingest_paper` instead of fetch→sample→embed-index→transcript, finishing `indexed` with `frame_count` = chunks indexed and `progress` over pages parsed; unlink the scratch file in the flow's `finally` (FR-027). Keep the flow name `ms-ingest-video` and make **no change** to [src/jobs.py](../../src/jobs.py), [src/worker.py](../../src/worker.py), or [src/dispatcher.py](../../src/dispatcher.py) (research.md R-008)
- [ ] T017 [US1] Confirm the video branch of `ingest_video` in [src/ingest/pipeline.py](../../src/ingest/pipeline.py) is reached by an identical code path as before (the guard added in T016 is the only change on it), and that a paper never enters the `sampling` status — the lifecycle stays `pending → queued → fetching → embedding → indexed|skipped|failed` with **no new status value anywhere** (FR-004a, research.md R-006)

**Checkpoint**: Run [quickstart.md](./quickstart.md) Scenario 1 end-to-end (register → `202` under 1s → poll to `indexed` → appears in the listing with `kind:"paper"`), plus the Scenario 1 auth check (no bearer → `401`, no row created) and the Scenario 8 failure/retry/delete/duplicate table. US1 is independently demonstrable here — the paper is indexed even though citations still collapse.

---

## Phase 4: User Story 2 - One question, papers and videos together, with real page numbers (Priority: P1)

**Goal**: One question retrieves paper passages and video moments together in one ranked citation list; paper citations carry the real retrieved page (distinct per page, collapsed within a page, at most 3 per paper), no timestamp/thumbnail, and video-only libraries are byte-identical to before.

**Independent Test**: With one ≥40-page paper indexed, ask a question its answer covers on ≥3 well-separated pages and confirm ≥3 citations each naming a different, correct page (contrast against the collapse baseline captured in T018). Separately, with a paper and a video indexed, ask a question both cover and confirm both appear in one list. [quickstart.md](./quickstart.md) Scenarios 0, 2, 3, 4, 5, 7.

**Depends on**: US1 (needs indexed paper chunks to retrieve). Phase 2 alone is not enough.

### Implementation for User Story 2

- [ ] T018 [US2] **Capture the SC-003 baseline first**: with US1's indexing in place but before T019, ask a multi-page question and record the observed output showing **exactly one collapsed citation** for the paper (every chunk lands at `t = 0.0` inside one `FUSION_WINDOW_S` bucket). Save it into [quickstart.md](./quickstart.md) Scenario 0 — SC-003 requires the pre-existing behaviour be reproducible *before* the change
- [ ] T019 [US2] Make the window-matching predicate in `_fuse()` in [src/rag/search.py](../../src/rag/search.py#L31) conditional on `hit.get("kind") == "paper"`: a paper hit matches a window iff same `video_id` **and** same `page`; a video hit keeps its **character-for-character existing** `abs(w["t"] - h["t"]) <= FUSION_WINDOW_S` condition plus a paper-window exclusion. Do not generalize both kinds into a shared window-key helper (FR-014, research.md R-004, plan.md Post-Phase 1 note)
- [ ] T020 [US2] Add `MAX_CITATIONS_PER_PAPER = 3` as a module constant in [src/rag/search.py](../../src/rag/search.py) and apply it **after the RRF sort and before the `[:k]` trim**, counting only windows whose kind is `paper`, so the surviving 3 are that paper's best pages and freed slots fall to the next-ranked evidence of any kind. **Never cap videos** (FR-015a, research.md R-005)
- [ ] T021 [US2] Build the paper citation shape in `retrieve()` in [src/rag/search.py](../../src/rag/search.py#L103): add `kind` to **every** citation (`"video"` for existing ones) and `page` (null for videos); for a paper set `ms`/`timestamp`/`idx`/`thumbnail`/`media_url` to `null`, `deeplink` to `<url>#page=<page>`, `transcript` to the retrieved passage, `modalities` to `["text"]` (FR-016, data-model.md §4, contracts/http-api.md)
- [ ] T022 [US2] Emit `page` alongside `timestamp` from `_build_moments()` in [src/rag/search.py](../../src/rag/search.py#L182), keeping the frame fetch gated on `idx is not None` so a paper contributes text-only evidence (FR-017)
- [ ] T023 [US2] Extend `_fallback_answer()` in [src/rag/search.py](../../src/rag/search.py#L158) to describe a **page** when the top citation is a paper, instead of reading `top["timestamp"]` which would render `None` for a paper-only library — the no-LLM path must work keyless (FR-012/SC-012, constitution III)
- [ ] T024 [P] [US2] Change `_label()` in [src/llm.py](../../src/llm.py#L148) to emit `[n] page N of "…"` when `m["page"]` is set, and produce the existing `[n] @ 04:12` string **byte-identically** when it is `None` so the model never sees a paper at `00:00` (FR-017)
- [ ] T025 [P] [US2] Render paper citations in [ui/index.html](../../ui/index.html): branch on `c.kind === "paper"` (not on `c.page != null`) to show `p. <page>` with no thumbnail placeholder and no `00:00`, and open the source URL at the cited page instead of a player in the modal. Keep it a single file with no build step (FR-016, US2-AS5)
- [ ] T026 [US2] Confirm by inspection that `_validate_citations()` in [src/rag/search.py](../../src/rag/search.py#L173) needs **no change** (it already bounds `[n]` by the citation count) and that `CROSS_MODAL_BOOST`, `CONFIDENCE_THRESHOLD`, `TEXT_CONFIDENCE_THRESHOLD`, and `FUSION_WINDOW_S` are **not modified** — FR-021 is a decision to change nothing, and FR-022's visibility guarantee already holds because `best_text` reads the top text hit regardless of kind (FR-018/021/022, plan.md Summary)

**Checkpoint**: [quickstart.md](./quickstart.md) Scenario 2 (≥3 distinct page citations, manual page-accuracy check, same-page collapse), Scenario 3 (mixed answer, cap respected), Scenario 5 (papers-only does not abstain; keyless repeat), Scenario 7 (no invented pages), and **Scenario 4 — the `diff /tmp/before.json /tmp/after.json` must be empty** (SC-009).

---

## Phase 5: User Story 3 - Papers queue fairly alongside other tenants' videos (Priority: P2)

**Goal**: Papers are admitted by the same fair round-robin scheduler as videos and count against the in-flight ceiling — with **zero new code**. This phase is verification of the C-001 payoff, not implementation.

**Independent Test**: With `DISPATCH_MAX_INFLIGHT=2`, tenant A registers 20 papers and tenant B registers 1 video immediately after; B's video leaves `pending` within the first 2 dispatcher rounds, and the in-flight count never exceeds 2. [quickstart.md](./quickstart.md) Scenario 6.

**Depends on**: US1 (papers must reach `pending` and be processable). Independent of US2.

- [ ] T027 [US3] Confirm with `git diff` that [src/dispatcher.py](../../src/dispatcher.py), [src/jobs.py](../../src/jobs.py), [src/worker.py](../../src/worker.py), and the `wfq_claim`/`count_inflight` functions in [src/db.py](../../src/db.py#L180) are **untouched by this feature** — if any of them changed, the C-001/R-008 design was violated and the change must be reverted (FR-023/024/025)
- [ ] T028 [US3] Confirm `INFLIGHT_STATUSES` in [src/config.py](../../src/config.py#L113) is unmodified and already contains `fetching` and `embedding`, the only two in-progress states a paper visits — so every in-progress paper occupies capacity with no edit (FR-024, data-model.md §1 Lifecycle)
- [ ] T029 [US3] Run [quickstart.md](./quickstart.md) Scenario 6 with `DISPATCH_MAX_INFLIGHT=2`: record that tenant B's video is admitted within the first 2 rounds (SC-007) and that `SELECT count(*) FROM ms_videos WHERE status = ANY(inflight)` never exceeds 2 across the run (SC-008)
- [ ] T030 [US3] Run the Scenario 6 dispatch-failure check: stop Prefect mid-run and confirm papers whose dispatch failed return to `pending` with a `dispatch:` error and are re-admitted on the next tick — not lost, not double-admitted (US3-AS4)

**Checkpoint**: All three user stories independently demonstrable.

---

## Phase 6: Polish & Cross-Cutting Concerns

- [ ] T031 Run the two constitution quality gates from the repo root: `python -m py_compile src/**/*.py` passes and `docker compose up --build` boots API, worker, and CLIP service cleanly
- [ ] T032 [P] Record the observed output (actual JSON, not paraphrase) for every scenario into [quickstart.md](./quickstart.md)'s acceptance summary — the spec's verification bar is an actual run with output recorded, covering SC-001 … SC-012
- [ ] T033 [P] Update the "What this is" / architecture sections of [CLAUDE.md](../../CLAUDE.md) and [README.md](../../README.md) to state that the manifest holds two kinds of source item and that `moments_text` carries both transcript and paper chunks — one or two sentences, no restructuring (constitution II)
- [ ] T034 Review the full diff against the constitution: every changed line traces to an FR; no new env knob in [src/config.py](../../src/config.py) or [.env.example](../../.env.example) beyond the T002 comments; no new route, module, collection, or Prefect deployment; no `os.getenv` outside `src/config.py`; every new Qdrant payload and Postgres row is `user_id`-tagged
- [ ] T035 Commit in small scoped commits per the repo git workflow — deps/config, schema, ingest module, pipeline branch, API surface, fusion/citations, UI, docs — with **no `Co-Authored-By` trailer**

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: No dependencies — start immediately
- **Foundational (Phase 2)**: Depends on Phase 1 — **BLOCKS all user stories**
- **US1 (Phase 3)**: Depends on Phase 2
- **US2 (Phase 4)**: Depends on Phase 2 *and on US1* — retrieval needs indexed paper chunks to be observable
- **US3 (Phase 5)**: Depends on Phase 2 *and on US1* — needs papers that reach `pending`/processing. Independent of US2; US2 and US3 can run in parallel
- **Polish (Phase 6)**: Depends on all desired stories

### User Story Dependencies

```
Setup → Foundational → US1 (P1, MVP) ─┬→ US2 (P1)  ← the feature's payoff
                                      └→ US3 (P2)  ← verification only, zero code
```

US2's dependency on US1 is real and unavoidable: a paper must be indexed before its citations can
be page-distinct. US2 is still independently *testable* — its acceptance is asked of the read path
only, and T018 deliberately captures the pre-change behaviour so the fix is measurable.

### Within Each User Story

- US1: paper module (T007–T011) → API surface (T012–T013) → pipeline wiring (T014–T017)
- US2: baseline capture (T018) **before** the fusion change (T019) → cap → citation shape → consumers
- US3: no ordering constraint; all four tasks are observations

### Parallel Opportunities

- T001 and T002 are different files — parallel
- T007 is a brand-new file and can start the moment Phase 2 lands, in parallel with nothing else touching it
- Within US1: T012/T013 ([src/api/videos.py](../../src/api/videos.py)) and T014–T017 ([src/ingest/pipeline.py](../../src/ingest/pipeline.py)) are different files and can proceed in parallel once T007–T011 exist
- Within US2: T024 ([src/llm.py](../../src/llm.py)) and T025 ([ui/index.html](../../ui/index.html)) are parallel with each other and with the `src/rag/search.py` work (T019–T023, T026), which is strictly sequential among itself — one file
- US2 and US3 in parallel once US1 is done
- T032 and T033 are parallel

---

## Parallel Example: User Story 1

```bash
# After T007–T011 (src/ingest/paper.py) is complete, two files proceed together:
Task: "T012 Extend RegisterRequest/register() with kind in src/api/videos.py"
Task: "T014 Add t_ingest_paper task in src/ingest/pipeline.py"
```

## Parallel Example: User Story 2

```bash
# Three different files, no shared state:
Task: "T019 Conditional window predicate in src/rag/search.py"
Task: "T024 page label in src/llm.py"
Task: "T025 paper citation card in ui/index.html"
```

---

## Implementation Strategy

### MVP First (US1 only)

1. Phase 1 Setup → 2. Phase 2 Foundational (blocks everything) → 3. Phase 3 US1
4. **STOP and VALIDATE**: quickstart Scenarios 1 and 8 — a paper registers, indexes, fails
   distinguishably, retries, and deletes
5. This is a shippable slice: papers are first-class manifest items with observable status. They
   retrieve as one collapsed citation — which is exactly the T018 baseline US2 improves on

### Incremental Delivery

1. Setup + Foundational → the `kind` column exists, nothing behaves differently
2. + US1 → papers index (**MVP**)
3. + US2 → page-distinct citations, mixed answers, no video regression (**the payoff**)
4. + US3 → fair scheduling demonstrated (no code)
5. + Polish → gates, recorded output, docs

### Suggested MVP Scope

**Phases 1–3 (T001–T017).** US1 alone is demonstrable and useful. Note, however, that US1 and US2
are **co-P1** in the spec ("a paper that indexes but retrieves as a single citation is not a usable
feature") — so US1 is the right *first checkpoint*, not the right place to stop shipping.

---

## Notes

- **No test tasks by design** — no test suite, no linter; the bar is boot + `py_compile` + a
  recorded run (constitution "Quality Gates", spec Assumptions "Verification bar")
- The two magic numbers (`MAX_PAGES = 500`, `MAX_CITATIONS_PER_PAPER = 3`) are module constants
  *precisely because* FR-006a/FR-015a forbid them becoming knobs — do not move them to
  `src/config.py`
- FR-021 is a decision to **write no code**; T026 exists to make "unchanged" an explicit,
  verified outcome rather than an omission
- Story 3 is entirely verification: if it needs code, the design was violated (T027)
- SC-009 (`diff` empty for a papers-free library) is the sharpest constraint — T019's
  character-for-character preservation of the video predicate is what protects it
