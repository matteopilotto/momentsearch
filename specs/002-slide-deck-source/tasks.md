# Tasks: Slide Decks as a Third Source Type

**Input**: Design documents from `/specs/002-slide-deck-source/`

**Prerequisites**: [plan.md](./plan.md), [spec.md](./spec.md), [research.md](./research.md), [data-model.md](./data-model.md), [contracts/](./contracts/), [quickstart.md](./quickstart.md)

**Tests**: This repository has **no test suite and no linter** (constitution → Quality Gates). No test tasks are generated. The verification bar for every task is: the app still boots, `python -m py_compile src/**/*.py` passes, and retrieval/ingest changes require an actual run per [quickstart.md](./quickstart.md) with the observed output recorded.

**Organization**: Tasks are grouped by user story so each story can be implemented, verified, and demoed independently.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks)
- **[Story]**: Which user story this task belongs to (US1, US2, US3, US4)
- Every task names the exact file path it touches

## Path Conventions

Single Python package at the repo root: `src/` (API, worker, ingest, rag), `ui/index.html` (no build step), `Dockerfile` + `requirements.txt` at root. Paths below are repo-relative and match [plan.md](./plan.md) § Project Structure.

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Capture the no-regression baseline *before any code changes*, then land the two new dependencies and the presign gate widening. No env knob is introduced; `.env.example` is deliberately untouched.

- [X] T001 Capture the SC-009 baseline **before editing any source file**: run the 3-question loop from [quickstart.md](./quickstart.md) §7 against a videos+papers library with no decks and save the citation JSONL to `/tmp/before.jsonl`; record the questions used in the run log so the same set can be replayed in T045
- [X] T002 [P] Add `pypdfium2` to `requirements.txt` (slide → JPEG rendering, R-001)
- [X] T003 [P] Add `libreoffice-impress` to the apt install layer in `Dockerfile` (PPTX → PDF normalization, R-002)
- [X] T004 [P] Widen `ALLOWED_UPLOAD_TYPES` in `src/config.py` from `("video/",)` to also accept `application/pdf` and `application/vnd.openxmlformats-officedocument.presentationml.presentation`, keeping it a module constant with no env var and no `.env.example` change (R-011)
- [X] T005 Reword the `415` message in `presign()` in `src/api/videos.py` to name videos **and** slide decks (R-011, contracts/http-api.md)
- [X] T006 Verify the image: rebuild and confirm `soffice --version` and `python -c "import pypdfium2, pypdf"` both succeed inside the worker container per [quickstart.md](./quickstart.md) §0

**Checkpoint**: Baseline recorded, dependencies present, a deck file can pass the presign gate.

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Create the worker-only deck module with the fixed constants every story depends on. Nothing here is story-specific; both P1 stories read from it.

**⚠️ CRITICAL**: No user story work can begin until this phase is complete.

- [X] T007 Create `src/ingest/deck.py` with its module docstring and the five fixed constants — `RENDER_LONG_EDGE_PX = 1024`, `JPEG_QUALITY = 80`, `SPARSE_TEXT_CHARS = 120`, `MAX_CAPTIONS_PER_DECK = 20`, `CAPTION_PREFIX = "Slide image description (generated): "` — as module constants, **not** config knobs (R-006/R-007/R-008, FR-011/FR-024, D-012)
- [X] T008 In `src/ingest/deck.py`, keep every heavy import (`pypdfium2`, PIL, `subprocess`) **inside functions** so the API process never loads them, matching the lazy-import discipline `src/embeddings.py` uses for torch (Principle V, plan Constitution Check)

**Checkpoint**: The deck module exists with its constants; ingest and retrieval work can proceed in parallel.

---

## Phase 3: User Story 1 - Register a deck of either format and watch it become searchable (Priority: P1) 🎯 MVP

**Goal**: An operator registers a PDF deck by URL or a PPTX deck by upload, gets an immediate `pending` acknowledgment with no file I/O in the request, and a background worker converts, splits, renders, embeds, and indexes it to `indexed` with a slide count — observable, retryable, and deletable through the existing endpoints.

**Independent Test**: Register one PDF deck by URL and one PPTX deck by upload; confirm both acknowledgments carry `pending` and return in under 1s without any fetch or conversion; poll both until each reports `indexed` with a non-null `frame_count` equal to its slide count ([quickstart.md](./quickstart.md) §1).

### Registration (API process — no heavy work, Principle V)

- [X] T009 [US1] Extend `RegisterRequest.kind` and the kind guard in `register()` in `src/api/videos.py` to accept `"deck"` alongside `"video"` and `"paper"`, returning `400` on any other value (FR-001, contracts/http-api.md)
- [X] T010 [US1] Add the `kind == "deck"` **URL** branch to `register()` in `src/api/videos.py`: require `url` matching `^https?://`, mint a `dk_<10hex>` id, and `upsert_pending` with `source="pdf_url"`, `kind="deck"`, `storage_key=None`, `source_hash=None`, optional `title` (R-012, FR-002/FR-004, data-model §1)
- [X] T011 [US1] Add the `kind == "deck"` **upload** branch to `register()` in `src/api/videos.py`: reuse the presigned `up_<10hex>` id, re-verify the key starts with `uploads/{uid}/{video_id}` (`403` otherwise), HEAD the object (`404` / `413`), and `upsert_pending` with `source="upload"`, `kind="deck"` and the verified `storage_key` (FR-002, Principle IV)
- [X] T012 [US1] Confirm `register()` in `src/api/videos.py` returns `202 {"video_id":…,"status":"pending"}` for both deck shapes with **no** fetch, conversion, render, or parse in the request path, and that a missing/invalid bearer token is rejected before any row is written (FR-003, SC-001, US1-AS3)

### Acquisition and normalization (worker)

- [X] T013 [US1] Implement `fetch_deck(url, dest_dir) -> (Path, str)` in `src/ingest/deck.py`: stream the URL to scratch, accept **both** magic signatures `%PDF-` and `PK\x03\x04`, and map failures to the exact reason strings `unreachable source: HTTP <code>` / `not a slide deck: content-type <ct>` / `not a slide deck (expected PDF or PPTX)` (R-014, FR-010, data-model §1.3)
- [X] T014 [US1] Implement `convert_to_pdf(path, dest_dir) -> Path` in `src/ingest/deck.py`: return the path unchanged for a PDF, else run `soffice --headless --convert-to pdf --outdir <scratch> <file>` as a subprocess with a timeout, mapping `FileNotFoundError` → `PPTX conversion unavailable: LibreOffice is not installed`, non-zero exit or missing output → `PPTX conversion failed: <detail>`, `TimeoutExpired` → `PPTX conversion timed out`; **never** fall back to text-only (R-002, FR-014/FR-015, D-004)
- [X] T015 [US1] Implement `render_slides(pdf_path, ...)` in `src/ingest/deck.py` using `pypdfium2`: render each page so its long edge is `RENDER_LONG_EDGE_PX`, encode JPEG at `JPEG_QUALITY` via PIL, skip a slide whose render raises (leaving it with no image evidence), and raise `no slide could be rendered` when **zero** slides render (R-001/R-006, FR-012, Edge Cases)
- [X] T016 [US1] Implement `derive_title(...)` usage in `src/ingest/deck.py`: derive a displayable title from the PDF metadata or first slide, falling back to the filename in the URL or storage key, and **never** overwrite an operator-supplied title (FR-008); reuse `src/ingest/paper.py::derive_title` where it applies rather than re-implementing it

### Ingest flow wiring (worker)

- [X] T017 [US1] Add `t_ingest_deck(video_id, user_id)` to `src/ingest/pipeline.py`, modelled on `t_ingest_paper`, with the `fetching` stage: acquire bytes (URL → `deck.fetch_deck`; upload → `storage.download_to`), SHA-256 the **original pre-conversion** bytes into `source_hash`, run `db.find_duplicate` → `skipped` `"duplicate of <id>"`, then normalize PPTX → PDF (R-013/R-014, FR-022, D-014)
- [X] T018 [US1] In `t_ingest_deck` in `src/ingest/pipeline.py`, parse slide text by calling `src/ingest/paper.py::parse_pages()` **unchanged** — inheriting the encrypted, zero-page, and 500-page guards — and deliberately **omit** the paper path's zero-text failure check so an image-only deck proceeds (R-003, FR-011/FR-021, D-010/D-012)
- [X] T019 [US1] In `t_ingest_deck` in `src/ingest/pipeline.py`, add the `sampling` stage: call `storage.delete_prefix(storage.frame_prefix(user_id, video_id))` first, then upload each rendered slide to `storage.frame_key(user_id, video_id, slide)` with **1-based** slide numbering (R-005, FR-018/FR-019, D-013)
- [X] T020 [US1] In `t_ingest_deck` in `src/ingest/pipeline.py`, add the `embedding` stage: `vector_store.delete_video(user_id, video_id)` to clear both collections, CLIP-embed the slide JPEGs and `upsert_frames(..., ids=<slide numbers>)` with payload `{kind:"deck", slide, idx: slide, modality:"frame"}`, and chunk text via `paper.chunk_pages()` mapping `page` → `slide` then `upsert_chunks()` with payload `{kind:"deck", slide, modality:"text"}` (contracts/vector-payloads.md §1–§2, FR-016/FR-017/FR-018)
- [X] T021 [US1] In `t_ingest_deck` in `src/ingest/pipeline.py`, finalize the row: set `frame_count` to the slide count, `status="indexed"` only when at least one point was indexed, and map every raised reason to a terminal `failed` with that reason — no non-terminal end state (FR-010/FR-012, data-model §6)
- [X] T022 [US1] Add the `kind == "deck"` branch to the `ingest_video` flow in `src/ingest/pipeline.py` beside the existing `kind == "paper"` branch, dispatching to `t_ingest_deck` and bypassing fetch → sample → embed → transcript entirely (FR-013)
- [X] T023 [US1] Verify retry and delete need no code change: retry a deck through `POST /api/videos/{id}/retry` and delete one through `DELETE /api/videos/{id}` in `src/api/videos.py`, confirming the existing calls purge both Qdrant collections, the `frames/{uid}/{id}/` prefix, the uploaded object, and the manifest row (FR-009, contracts/http-api.md)

**Checkpoint**: Both deck formats register, index, list, retry, and delete. US1 is independently demonstrable via [quickstart.md](./quickstart.md) §1 and §5. Retrieval still behaves exactly as before — decks are indexed but not yet specially cited.

---

## Phase 4: User Story 2 - Ask one question, get one answer citing a video, a paper, and a deck slide (Priority: P1)

**Goal**: One question returns one ranked answer whose citations mix video timestamps, paper pages, and deck slide numbers — each deck citation naming the retrieved slide, showing that slide's thumbnail, linking at that slide, and never showing a time — with the existing paper special case generalized into one kind-aware rule and video/paper behaviour byte-identical.

**Independent Test**: With one deck, one paper, and one video indexed, ask a question all three cover and confirm one answer returns citations from all three with the locator each kind demands; separately confirm ≥3 distinct correct slide numbers for a 3-slide question, ≤3 citations per deck, and an empty `diff` against `/tmp/before.jsonl` for a deck-free library ([quickstart.md](./quickstart.md) §2, §7).

**Dependency note**: US2's retrieval work needs indexed deck points to observe, so run it after US1 in a single-developer sequence. Its code changes are in disjoint files from US1's, so they can be written in parallel by a second developer.

### Fusion — one kind-aware rule (FR-028, the one deliberate rewrite)

- [X] T024 [US2] Replace the `is_paper` computation in `_fuse()` in `src/rag/search.py` with a single `locator` key: `hit["page"]` when `kind == "paper"`, `hit["slide"]` when `kind == "deck"`, `None` otherwise; carry `locator` (and `kind`) on the window dict in place of `is_paper`/`page` (R-010, FR-027)
- [X] T025 [US2] Rewrite the window-matching predicate in `_fuse()` in `src/rag/search.py` so a locator-carrying hit matches on `same video_id AND equal locator`, while the locator-less arm keeps the existing video expression **character-for-character** with only its guard changing from `not w.get("is_paper")` to `w.get("locator") is None` (R-010, FR-027/FR-039, SC-009)
- [X] T026 [US2] Gate the `CROSS_MODAL_BOOST` multiplication in `_fuse()` in `src/rag/search.py` on `w.get("locator") is None`, so a deck slide scores as the plain sum of its best hit per branch with no multiplier — a no-op for videos and papers (R-010, FR-032, D-009)
- [X] T027 [US2] Confirm `_fuse()` in `src/rag/search.py` tolerates visual hits carrying no `ms`/`t_start` at all: `ranked()`'s existing `h.get("t_start", h.get("ms", 0)/1000)` must resolve to `0.0` for a deck image hit and nothing in bucketing may assume a timestamp exists (FR-029, contracts/vector-payloads.md §1)
- [X] T028 [US2] Rename `_cap_per_paper` to `_cap_per_document` in `src/rag/search.py` and change its predicate from `w.get("is_paper")` to `w.get("locator") is not None`, keeping the cap at **3** and leaving videos uncapped; update its call site in the answer path (FR-031, D-008)

### Citation building and the answer path

- [X] T029 [US2] Add the deck citation branch in the citation builder in `src/rag/search.py`: emit `kind:"deck"`, `slide`, `idx = slide`, `thumbnail = _thumb_url(user_id, video_id, slide)` **always**, `page/ms/timestamp/media_url = null`, `transcript` = the text hit's excerpt or `null`, and `modalities` reflecting only the branches that actually hit (FR-033/FR-034/FR-035, D-015, contracts/http-api.md)
- [X] T030 [US2] Add `slide: None` to the video and paper citation shapes in `src/rag/search.py` so `slide` is present on every citation as an additive field that existing consumers ignore (data-model §5, SC-009)
- [X] T031 [US2] Build the deck deeplink in `src/rag/search.py`: `<url>#page=<slide>` for a URL-registered deck, and the stored-object URL (presigned GET, else `/api/video/{id}?u=<uid>`) with `#page=<slide>` appended for an uploaded deck — never a media playback URL (FR-034, SC-005)
- [X] T032 [US2] Extend `_where()` in `src/rag/search.py` to return `f"slide {c['slide']}"` for `kind == "deck"`, and extend the `_fallback_answer` lead-in so a deck-only library produces a grounded retrieval-only summary rather than abstaining (FR-038, Principle III)
- [X] T033 [US2] Extend `_build_moments()` in `src/rag/search.py` so a deck citation hands the LLM its slide image (fetched from `frame_key(user, item, slide)`) and its excerpt, with no time field (FR-036)
- [X] T034 [US2] Extend `_label()` in `src/llm.py` to emit `slide N of "<title>"` for deck moments, leaving the paper (`page N of …`) and video (`@ MM:SS`) branches byte-identical (FR-036, SC-005, contracts/http-api.md § What the LLM sees)
- [X] T035 [US2] Confirm `_validate_citations` in `src/rag/search.py` needs no change and still strips invented `[n]` references from a deck-containing answer, so no slide number ever originates from the model (FR-037, SC-004)

### UI citation rendering (`ui/index.html`, no build step)

- [X] T036 [US2] In `renderSources()` in `ui/index.html`, replace the `isPaper` test with `isDoc = c.kind==="paper" || c.kind==="deck"` for the "no player, open the source" behaviour while keeping thumbnail suppression **paper-only**, and render the anchor as `slide N` for a deck (R-015, SC-005/SC-010)
- [X] T037 [US2] In `playCitation()` in `ui/index.html`, add the same deck branch: show the slide thumbnail, label the modal `Slide N`, open the deeplink instead of the player, and never render a timestamp or `00:00` for a deck (R-015, SC-005)
- [X] T038 [US2] Run the SC-009 regression gate: replay T001's questions against the same deck-free library and `diff /tmp/before.jsonl /tmp/after.jsonl`; an empty diff is required before anything else in this story is accepted (FR-039, SC-009, [quickstart.md](./quickstart.md) §7)

**Checkpoint**: US1 and US2 both work. A single question returns mixed video/paper/deck citations with correct, grounded, time-free deck locators, and existing libraries are unchanged.

---

## Phase 5: User Story 3 - A slide is found by what it looks like as well as by what it says (Priority: P2)

**Goal**: Sparse-text slides get a best-effort machine description that is always marked as such, image-only decks index and retrieve normally, and the whole path works with **no** LLM or embeddings key configured at all.

**Independent Test**: Index an image-heavy deck with almost no text; confirm it reaches `indexed` (not `failed`) and that a question about a slide's visual content cites it. Repeat with every LLM/embeddings key unset and confirm the deck still indexes, retrieves, and cites with zero captions ([quickstart.md](./quickstart.md) §3).

- [X] T039 [US3] Implement `caption_slides(...)` in `src/ingest/deck.py`: select slides whose stripped extracted text is shorter than `SPARSE_TEXT_CHARS`, order **sparsest first**, take at most `MAX_CAPTIONS_PER_DECK`, and caption each by calling `llm.answer()` with that slide's single image using the config from `rag.search.resolve_llm(user_id)` (R-007/R-009, FR-024)
- [X] T040 [US3] Make `caption_slides(...)` in `src/ingest/deck.py` unconditionally best-effort: a `None` config, a provider error, a rate limit, or any exception returns the captions produced so far and **never** propagates, mirroring the transcript branch's precedent (FR-023, D-005, SC-007)
- [X] T041 [US3] Emit each caption from `t_ingest_deck` in `src/ingest/pipeline.py` as its **own** `moments_text` point carrying the same `(video_id, slide)` and `kind:"deck"`, with `text` prefixed by `CAPTION_PREFIX` so the mark survives into the citation card, the modal, the LLM prompt, and `_fallback_answer` with no per-site plumbing (R-008, FR-025, D-006, SC-008)
- [X] T042 [US3] Verify the keyless path end to end per [quickstart.md](./quickstart.md) §3b: with no `LLM_API_KEY`, no `LLM_BASE_URL`, `TEXT_EMBED_PROVIDER=fastembed`, and no per-tenant LLM row, a deck indexes with zero captions, retrieves, and returns citations backed by `_fallback_answer` (FR-020/FR-023, SC-007, Principle III)
- [X] T043 [US3] Verify the single-branch citation guarantees per [quickstart.md](./quickstart.md) §3d: a text-only hit shows the correct slide thumbnail with an excerpt, an image-only hit shows the thumbnail with `transcript: null` and reads correctly, a both-branch hit collapses to one citation scored as the plain sum with **no** ×`CROSS_MODAL_BOOST`, and no post-fusion lookup back-fills anything (FR-033/FR-035, D-015, SC-010)

**Checkpoint**: All three content stories work. Decks are genuinely multimodal, captions are honest, and retrieval never needs a key.

---

## Phase 6: User Story 4 - Decks queue fairly alongside other tenants' work (Priority: P2)

**Goal**: A batch of decks from one tenant does not delay another tenant's single video, and in-progress decks count toward the in-flight ceiling exactly as videos and papers do.

**Independent Test**: With `DISPATCH_MAX_INFLIGHT=2`, register 20 decks as tenant A and 1 video as tenant B immediately after; confirm B's video is admitted within the first 2 dispatch rounds and every admission line reports `n ≤ 2` ([quickstart.md](./quickstart.md) §4).

**This story requires zero new code** (R-016, D-011) — it is the payoff of reusing the manifest and the existing status vocabulary. It is verification work; a failure here is a regression, not a gap.

- [ ] T044 [US4] Confirm by inspection that `src/dispatcher.py`, `src/db.py::wfq_claim`/`count_inflight`, and `VIDEO_STATUSES`/`INFLIGHT_STATUSES` in `src/config.py` are **unmodified** by this feature, and that deck ingest introduces no status value outside the existing vocabulary (FR-007/FR-041, R-016)
- [ ] T045 [US4] Run the fair-scheduling scenario from [quickstart.md](./quickstart.md) §4 and record the `[dispatch] admitted …` lines showing tenant B's video admitted within the first 2 rounds and in-flight never exceeding the ceiling with decks counted (FR-040/FR-041, SC-013)
- [ ] T046 [US4] Verify atomic claiming and dispatch-failure recovery: with two schedulers running, each pending deck is handed out exactly once, and a deck whose dispatch fails returns to `pending` and is re-admitted rather than lost or double-admitted (FR-042, US4-AS4/AS5)

**Checkpoint**: All four user stories verified.

---

## Phase 7: Polish & Cross-Cutting Concerns

- [ ] T047 Run the full failure-mode matrix from [quickstart.md](./quickstart.md) §6 and record each `status`/`error` pair: 404 URL, HTML page, `.jpg` URL, encrypted PDF, missing `soffice`, 0-page PDF, 501-slide deck, unrenderable deck, and duplicate registration — every one terminal, distinguishable, with zero indexed points and zero slide images (FR-010/FR-012, SC-016/SC-017)
- [ ] T048 Verify the partial-failure cases do **not** fail the deck: one slide whose text extraction fails still indexes carried by its image, and one slide that fails to render leaves the rest indexed and that slide uncited — never with a placeholder or another slide's image ([quickstart.md](./quickstart.md) §6, Edge Cases)
- [ ] T049 Verify idempotence and deletion per [quickstart.md](./quickstart.md) §5: after a retry, both collections and `frames/{uid}/{id}/` hold the **same** counts as the first run, and after a delete the same question returns zero citations from that deck and its thumbnails no longer serve (FR-009/FR-018, SC-014/SC-015)
- [ ] T050 Verify tenancy per [quickstart.md](./quickstart.md) §5: repeat the ask as a second tenant and confirm zero citations from the first tenant's deck and that its slide image keys are unreachable (FR-043, Principle IV)
- [ ] T051 Verify PDF/PPTX parity per [quickstart.md](./quickstart.md) §1c: the same content registered in both formats produces matching `frame_count`, the same citation shape, and equivalent retrieval (SC-011, US1-AS8)
- [ ] T052 Update the "What this is", Architecture, and Invariants sections of `CLAUDE.md` to name decks as the third source type, the deck ingest stages, and the slide-image key layout — keeping the edit surgical (constitution Principle II)
- [ ] T053 Run the standing verification bar one final time across the whole change set: `python -m py_compile src/**/*.py` and a booting app (`curl $API/api/health`), with the result recorded (constitution → Quality Gates)
- [ ] T054 Record the acceptance run per [quickstart.md](./quickstart.md) § Recording results — pasting the SC-003 slide list, the SC-005 deck-citation fields, the SC-007 keyless run, and the SC-009 diff verbatim, since those four cannot be re-derived from the code

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: No dependencies. **T001 must run before any source file is edited** — the SC-009 baseline is unrecoverable afterwards.
- **Foundational (Phase 2)**: Depends on Phase 1. Blocks all user stories.
- **US1 (Phase 3)**: Depends on Phase 2. No dependency on any other story.
- **US2 (Phase 4)**: Depends on Phase 2 for code; depends on US1 for *observable* verification (T038 excepted — the SC-009 gate needs no deck).
- **US3 (Phase 5)**: Depends on Phase 2 and on US1's `t_ingest_deck` (T017–T022) for the captioning hook; T043 additionally needs US2's citation shape.
- **US4 (Phase 6)**: Depends on US1 only (decks must be registrable). Zero code.
- **Polish (Phase 7)**: Depends on all stories being complete.

### Within Each User Story

- US1: registration (T009–T012) → deck module functions (T013–T016) → flow wiring (T017–T022) → reuse verification (T023). T013–T016 are independent of T009–T012.
- US2: fusion (T024–T028, all in `_fuse`/`_cap_per_document`, sequential) → citations (T029–T033) → LLM label (T034) → UI (T036–T037) → the SC-009 gate (T038, last).
- US3: caption implementation (T039–T040) → pipeline emission (T041) → verification (T042–T043).

### Parallel Opportunities

- **Phase 1**: T002, T003, T004 touch three different files and run in parallel (T005 follows T004's file).
- **US1**: T013, T014, T015, T016 are four independent functions in `src/ingest/deck.py` — parallelizable if split by function; T009–T012 in `src/api/videos.py` run in parallel with all of them.
- **US2**: T036 and T037 (`ui/index.html`) can be written in parallel with the Python work in `src/rag/search.py` and `src/llm.py`; T034 (`src/llm.py`) is independent of T024–T033.
- **Cross-story**: with two developers, US1 (`src/api/videos.py`, `src/ingest/`) and US2 (`src/rag/search.py`, `src/llm.py`, `ui/index.html`) touch disjoint files and can be built simultaneously — only US2's *verification* waits on US1.
- **Phase 7**: T047–T051 are independent verification runs; T052 is an independent doc edit.

---

## Parallel Example: User Story 1

```bash
# The four deck-module functions are independent of each other:
Task: "Implement fetch_deck() in src/ingest/deck.py"          # T013
Task: "Implement convert_to_pdf() in src/ingest/deck.py"      # T014
Task: "Implement render_slides() in src/ingest/deck.py"       # T015
Task: "Implement title derivation in src/ingest/deck.py"      # T016

# In parallel, in a different file:
Task: "Add the kind=='deck' register branches in src/api/videos.py"   # T009–T012
```

## Parallel Example: User Story 2

```bash
Task: "Extend _label() for deck moments in src/llm.py"                # T034
Task: "Add the deck branch to renderSources() in ui/index.html"       # T036
Task: "Add the deck branch to playCitation() in ui/index.html"        # T037
# while T024–T033 proceed sequentially in src/rag/search.py
```

---

## Implementation Strategy

### MVP First (User Story 1 only)

1. Phase 1 Setup — **T001 first**, before touching any source file.
2. Phase 2 Foundational.
3. Phase 3 US1.
4. **STOP and VALIDATE**: [quickstart.md](./quickstart.md) §1 and §5 — both formats register, index, retry, and delete.
5. Demo: decks are first-class manifest items with observable status and format parity.

### Incremental Delivery

1. Setup + Foundational → dependencies and constants in place, baseline captured.
2. **+ US1** → decks index and are manageable (MVP).
3. **+ US2** → mixed-source answers with grounded slide citations; SC-009 diff must be empty.
4. **+ US3** → visual findability, captions, keyless guarantee.
5. **+ US4** → fair-scheduling verification (no code).
6. **+ Polish** → failure matrix, idempotence, tenancy, docs, final verification bar.

### Commit Discipline

Per `CLAUDE.md` and the constitution: work on `feat/slide-deck-source`, commit progressively in small scoped commits (one concern each — e.g. "deps", "presign gate", "deck register branch", "deck ingest flow", "kind-aware fusion", "deck citation UI"), and never append a `Co-Authored-By` or "generated with" trailer.

---

## Notes

- **No new env knob.** 500 slides, ≤3 citations per document, 1024 px, 120 chars, 20 captions are all module constants. `.env.example` is not in the change set (Principle I, FR-011/FR-024, D-012).
- **No new route, status value, arrival mode, collection, payload index, or DDL.** If a task seems to need one, the design has been misread — re-read [data-model.md](./data-model.md) §7.
- **`src/db.py`, `src/dispatcher.py`, `src/storage.py`, `src/rag/vector_store.py`, and `src/ingest/paper.py` are not modified at all.** A diff touching them is a scope violation (plan Constitution Check, Principle II).
- **T038 (SC-009 empty diff) is the hard gate.** A non-empty diff means the `_fuse()` generalization changed the video predicate and must be corrected before anything else is accepted.
- **The `(video_id, slide)` join is reconstructed at query time only.** Nothing may back-fill a missing excerpt or image hit after fusion (D-015/FR-033).
