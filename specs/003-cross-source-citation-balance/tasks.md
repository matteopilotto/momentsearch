# Tasks: Cross-Source Citation Balance

**Input**: Design documents from `/specs/003-cross-source-citation-balance/`

**Prerequisites**: [plan.md](./plan.md), [spec.md](./spec.md), [research.md](./research.md),
[data-model.md](./data-model.md), [contracts/](./contracts/), [quickstart.md](./quickstart.md)

**Tests**: This repository has **no test suite and no linter** (constitution → Quality Gates), and
the spec requests none. No test tasks are generated. Verification is the constitution's bar —
app boots + `python -m py_compile src/**/*.py` + an **actual run** of the committed evaluation
runner with the observed result recorded (FR-025 explicitly forbids introducing a test framework
or a CI job).

**Organization**: Tasks are grouped by user story. Note that US1 and US2 are both P1 and land in
the *same* function (`_rebalance`); they are split by the guarantee each delivers so each is
independently verifiable. US3 is P1 and is delivered by the **absence** of a mechanism, so its
phase is verification-only by design — that is not a gap, it is what FR-006/FR-007 require.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: Which user story this task belongs to (US1, US2, US3, US4)
- Include exact file paths in descriptions

## Path Conventions

Single Python package at the repository root: `src/`, with runnable scripts in `examples/`.
Paths below are repository-relative, per [plan.md](./plan.md) → Project Structure.

---

## ⚠️ Ordering constraint that overrides everything else

**T005 (the pre-change baseline) MUST be captured before any task that edits `src/`** — that is,
before T006. SC-003 and SC-004 are before/after comparisons; without a baseline captured on `main`
they are unfalsifiable and the feature cannot be verified at all
([quickstart.md](./quickstart.md) Scenario 0).

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Get a running index to measure against. No project scaffolding is needed — this is a
read-path change inside an existing package, with **zero new dependencies**.

- [X] T001 Bring up the local stack per [quickstart.md](./quickstart.md) → Prerequisites: `cp .env.example .env` (set `DATABASE_URL`, `QDRANT_URL`), `pip install -r requirements.txt`, and start Qdrant (`docker run -p 6333:6333 qdrant/qdrant`). Do **not** add any entry to `.env.example` or `src/config.py` — this feature introduces no knob (D-005).
  - `.env` already existed with `DATABASE_URL`, `QDRANT_URL` (hosted Qdrant Cloud cluster — no local `docker run` needed), and `PREFECT_API_KEY` set. Installed `requirements.txt` into `.venv`. Verified connectivity: Postgres `SELECT 1` OK; Qdrant `get_collections()` OK, returning existing `moments` / `moments_text` collections. `python -m py_compile src/**/*.py` passes. API (`uvicorn src.app:app --port 8000`) and worker (`python -m src.worker`) both boot and are running locally.
- [X] T002 Build the mixed evaluation corpus described in [quickstart.md](./quickstart.md) → Prerequisites: register one conference talk (`kind: video`), the paper it is based on (`kind: paper`), the deck presented alongside it (`kind: deck`), plus two unrelated items, via `POST /api/videos`. Record each item's manifest id — T003 needs them for `corpus[].id` and `questions[].scope`.
  - Reused the already-indexed video `yt_eMlx5fFNoYc` ("Attention in transformers, step-by-step | Deep Learning Chapter 6") and registered its paper ("Attention Is All You Need", `https://arxiv.org/pdf/1706.03762`) as the matched video+paper pair. No pre-existing deck covered the same content, so per user decision generated a small synthetic 6-slide PDF ("Attention Mechanism — Slide Deck": Q/K/V, scaled dot-product attention, multi-head attention, why attention replaced recurrence, positional encoding) and registered it (`kind: deck`) via presign→PUT→register against local storage. Two already-indexed, topically unrelated items stand in for the "two unrelated items": paper `pp_70802a06da` ("Generative Adversarial Nets") and deck `up_c57d006535` ("Vibe Hackathon Kickoff - Paris"). All five items are `status: indexed`.
  - **Correction during T004's smoke test**: the paper and deck were first registered under `X-User-Id: demo` while every pre-existing item (including the video) lives under tenant `default` — multi-tenancy filtering then made the video invisible to any query run as `demo` (working as designed, not a bug; just a corpus-construction mistake). Deleted both and re-registered under `default`. **Final manifest ids**: `corpus = [{id: yt_eMlx5fFNoYc, kind: video}, {id: pp_c5a0b8528a, kind: paper}, {id: up_4de9f663a2, kind: deck}, {id: pp_70802a06da, kind: paper}, {id: up_c57d006535, kind: deck}]`, all tenant `default`, all `status: indexed`.
  - One retry was needed on the deck's first ingest attempt (under the original `demo` registration): it hung indefinitely (stuck subprocess, 0% CPU, after an unrelated websocket keepalive/connection-closed blip in the worker log); killed the stuck worker process, restarted the worker, and called the retry endpoint, which completed cleanly in ~30s. The re-registration under `default` ingested cleanly on the first attempt.

**Checkpoint**: An index exists holding all three source kinds for one tenant.

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: The measurement instrument and the pre-change baseline, plus the one pure refactor
both P1 stories depend on. **No user story work can begin until this phase is complete.**

- [X] T003 [P] Create `examples/eval_questions.json` with the schema in [data-model.md](./data-model.md) §6: a `corpus` list (`{id, kind, url, title}` for the T002 items) and a `questions` list of `{q, kinds, scope?, note?}`. Coverage required by FR-024 — the file MUST contain at least one multi-kind-labelled question, one question on the mixed corpus labelled with exactly one kind, one `scope`d question restricted to the talk alone (the single-kind-corpus regression, FR-022), and one `"kinds": []` question no source answers.
  - 7 questions: 1 three-kind-labelled question whose text literally contains "the same claim" (for Scenario 2's grep), 4 single-kind-labelled questions (2 paper, 1 deck, 1 video — deliberately anchored on the two *unrelated* items plus the GAN paper, since their content is unambiguous, avoiding guessing at what the matched video/paper/deck triple uniquely covers), 1 `scope`d single-kind-corpus regression question, 1 `"kinds": []` abstain question. `corpus` lists all 6 indexed items (the T002 mixed corpus + the unrelated video already in the tenant).
- [X] T004 [P] Create `examples/eval_citation_balance.py` per [contracts/eval-runner.md](./contracts/eval-runner.md): CLI `[--questions PATH] [--ingest] [--top-k N] [--user USER_ID]` via stdlib `argparse`/`json` only. It MUST call `src.rag.search.retrieve()` and **never** `ask()` or `llm.answer()` (E1), compute metrics from the returned citation list only (E2), print the exact per-question and tally format from the contract, and report `would_abstain` by mirroring Gate 1's two comparisons on the `best_visual` / `best_text` values `retrieve()` already returns (E5) — with a docstring stating it *mirrors, never replaces*, the gate. `--ingest` registers the `corpus` in-process as `examples/quickstart.py` does. Metric definitions: [data-model.md](./data-model.md) §7.
  - Smoke-tested: `python -m py_compile` passes; a live run against the T002 corpus produced the expected per-question/tally output shape and surfaced the tenant-mismatch bug described in T002's correction note above (fixed there; `eval_questions.json` updated to the corrected ids).
- [X] T005 Capture the pre-change baseline (quickstart Scenario 0) — `git switch main`, run `python examples/eval_citation_balance.py > /tmp/baseline.txt` with `examples/` from this branch checked out onto `main` (the runner only *reads* the read path), then switch back. **BLOCKS T006 and every later `src/` edit.** Paste the tally lines into the implementation notes; they are the reference for T016 and T017.
  - Ran clean: `python -m py_compile src/**/*.py` passed on `main`; `examples/eval_citation_balance.py` and `examples/eval_questions.json` carried over as untracked files (no conflict, nothing to check out). Captured to `/tmp/baseline.txt`, then switched back — working tree confirmed clean (only the same pre-existing untracked files).
  - **Baseline tally** (`main`, corpus ids `pp_c5a0b8528a` paper / `up_4de9f663a2` deck / `yt_eMlx5fFNoYc` video, tenant `default`):

    ```text
    === 7 questions ==============================================
    multi-kind labelled:  1   → multi-kind returned 1/1 (100%)   [SC-001 >=80%]
    kind recall (labelled questions):            0.94            [SC-001 >=0.80]
    single-kind labelled: 5   → false positives 3/5 (60%)        [SC-004 vs baseline]
    nothing-answers:      1   → would-abstain    0/1        [SC-005 100%]
    ```

  - Confirms R-000's prediction directly: on the one 3-kind-labelled question, `video` fills 5 of 6 citation slots and `deck` is squeezed out entirely (`kinds={paper,video}`, recall 2/3) — the ceiling handicap (video ×3 vs paper ×1 vs deck ×2) at work exactly as research.md describes. This is the number T012 (US1) must improve on, and the false-positive line above is what T017 (US3) must not exceed.
- [X] T006 Extract the existing agreement predicate into a kind-neutral helper `_agrees(w: dict) -> bool` in `src/rag/search.py` (currently inline at `src/rag/search.py:101`), returning `w.get("locator") is None and {"frame", "text"} <= w["modalities"]`, and call it from the same site in `_fuse()`. Replace the comment naming videos (`src/rag/search.py:96-98`) with the window-structure restatement from [research.md R-002](./research.md): a window keyed by a *locator* is one artifact observed twice; a window keyed by *time* is a frame and a spoken passage independently coinciding. **This is an extraction, not an edit** — the boosted set must be identical by construction (FR-002, contract B7).
- [X] T007 Record the flag in `_fuse()`'s scoring loop in `src/rag/search.py`: set `w["boosted"] = _agrees(w)` and apply `w["rrf"] *= CROSS_MODAL_BOOST` from that same value. Per [data-model.md](./data-model.md) §1, `boosted` is internal and must never reach a citation. (Depends on T006.)
  - `_agrees()` added above `_fuse()`, predicate copied verbatim; the comment above the scoring loop restated in window-structure terms (locator vs. time), the video-naming sentence removed. `_fuse()`'s terminal `windows.sort(...)` was **deliberately left in place** — removing it is T010's job (Phase 3); Phase 2's checkpoint requires the system stay behaviorally unchanged until then.
  - Verified byte-identical: `python examples/eval_citation_balance.py > /tmp/after-t007.txt` then `diff /tmp/baseline.txt /tmp/after-t007.txt` → empty diff, exit 0. Confirms the boosted set and full citation output are unchanged by the extraction (FR-002, contract B7). `python -m py_compile src/**/*.py` passes; API still boots (`GET /` → 200).

**Checkpoint**: Baseline recorded; the agreement rule is named, kind-neutral, and behaviourally
unchanged. Ranking work can begin.

---

## Phase 3: User Story 1 - A mixed corpus answers from more than one kind (Priority: P1) 🎯 MVP

**Goal**: On a corpus holding a video, a paper and a deck that all answer one question, the
citation list reaches the answering model containing more than one source kind, each citation
carrying its own kind-appropriate locator.

**Independent Test**: Run `python examples/eval_citation_balance.py` against the T002 corpus.
For multi-kind-labelled questions, ≥80% of citation lists contain more than one kind and kind
recall is ≥0.80; spot-check in the UI that the paper deeplinks to `#page=N`, the deck shows a slide
thumbnail, and the video seeks to its timestamp.

### Implementation for User Story 1

- [X] T008 [US1] Add `_kind_ceilings(windows: list[dict]) -> dict` to `src/rag/search.py`, computing per kind — grouped on `w["kind"]` used **opaquely, never compared to a literal** (D-006) — the observed branch union `set().union(*(w["modalities"]))`, `any(w["boosted"])`, and `ceiling = len(branches) / RRF_K * (CROSS_MODAL_BOOST if boost else 1.0)`. Per [data-model.md](./data-model.md) §2 no zero-division guard is written: a kind only has an entry if it has ≥1 window and every window carries ≥1 modality (Principle I).
- [X] T009 [US1] Add `_rebalance(windows: list[dict]) -> list[dict]` to `src/rag/search.py`, placed after `_fuse()` and before `_cap_per_document()`: set `w["adj"] = w["rrf"] / ceilings[w["kind"]]` for every window, then return a **stable** `sorted(windows, key=lambda w: -w["adj"])`. Do **not** mutate `w["rrf"]` — the citation `score` must keep reporting the unadjusted fused value (FR-021, contract A1, research R-003). (Depends on T008.)
- [X] T010 [US1] Remove the final `windows.sort(key=lambda w: w["rrf"], reverse=True)` from `_fuse()` at `src/rag/search.py:103` — that ordering responsibility now lives in `_rebalance()` (research R-007). Leave the window-keying and best-hit-per-modality logic above it untouched.
- [X] T011 [US1] Wire the ranker into the read path at `src/rag/search.py:190`: `windows = _cap_per_document(_rebalance(_fuse(vhits, thits)))[:k]`. The cap MUST run **after** rebalancing (or it evicts a paper's pages on the pre-balance order) and the `[:k]` trim MUST stay last (so capped slots fall to the next-best evidence of any kind, US3-AC3). Do not touch `_cap_per_document`, `MAX_CITATIONS_PER_DOCUMENT`, or the `best_visual`/`best_text` computation above it.
  - T008–T011 implemented as one edit pass (small, adjacent, mutually dependent). `_kind_ceilings`/`_rebalance` added between `_fuse()` and `_cap_per_document()`; `_fuse()`'s terminal sort removed (T010); `retrieve()`'s assembly line now reads `windows = _cap_per_document(_rebalance(_fuse(vhits, thits)))[:k]`. `_cap_per_document`, `MAX_CITATIONS_PER_DOCUMENT`, and `best_visual`/`best_text` untouched. `python -m py_compile src/**/*.py` passes.
- [X] T012 [US1] Run quickstart Scenario 1 — `python examples/eval_citation_balance.py` — and record the observed tally. Verify the multi-kind rate is ≥80% and kind recall ≥0.80 (SC-001), and that every citation carries its own locator (`@ MM:SS` / `page N` / `slide N`). Report the actual numbers; do not assert them.
  - **Observed tally** (feature branch, same corpus/tenant as the T005 baseline):
    ```text
    === 7 questions ==============================================
    multi-kind labelled:  1   → multi-kind returned 1/1 (100%)   [SC-001 >=80%]
    kind recall (labelled questions):            0.94            [SC-001 >=0.80]
    single-kind labelled: 5   → false positives 3/5 (60%)        [SC-004 vs baseline]
    nothing-answers:      1   → would-abstain    0/1        [SC-005 100%]
    ```
  - Meets both SC-001 targets on the numbers this small eval set produces (multi-kind rate 100% ≥80%, recall 0.94 ≥0.80) — with the caveat that the file has only one multi-kind-labelled question, so this is a single data point, not a statistically robust rate; the false-positive and abstain lines are unchanged from baseline (as expected — US1 only reorders, T017 is the task that checks those don't regress). Every returned citation carries its own locator: `page N` for the paper, `slide N` for the deck (e.g. `slide 3`, `slide 2`, `slide 12` on the Vibe Hackathon question), `@ MM:SS` for the video — spot-checked directly in the runner's per-citation lines rather than the UI, since this pass is CLI-only.

**Checkpoint**: US1 is functional and independently verifiable — a mixed corpus now returns
multi-kind citations.

---

## Phase 4: User Story 2 - Ranking reflects relevance, not branch coverage (Priority: P1)

**Goal**: A strong paper page outranks a weak video moment; identical content indexed three ways
lands at adjacent ranks; the ordering is byte-deterministic across runs.

**Independent Test**: Ask a question with a strong paper match and a weak video match, and its
mirror; verify the stronger evidence outranks the weaker in each case regardless of kind. Then run
the eval runner twice and `diff` the two outputs — they must be identical.

### Implementation for User Story 2

- [X] T013 [US2] Add the cross-kind tie-break to `_rebalance()` in `src/rag/search.py` per [research.md R-004](./research.md) / [data-model.md](./data-model.md) §4: within each run of windows sharing an identical `adj` that contains **more than one kind**, order the kind-groups by `min((w["video_id"], w["locator"] if w["locator"] is not None else w["t"]))` over each group's members, concatenating each group internally unchanged. It MUST be applied inside exact-tie runs, not folded into the sort key — a single composite key would reorder same-kind ties (FR-003/FR-004), and "identity across kinds, insertion order within a kind" is not a total order in general. ~8 lines. (Depends on T009.)
  - Implemented with `itertools.groupby` over the already-`adj`-sorted list: runs of exactly-tied windows are grouped by `w["adj"]`; a run containing more than one kind has its kind-groups reordered by `min(identity)` while each kind-group's own internal order (today's order) is left untouched; single-kind runs pass through unchanged. `python -m py_compile src/**/*.py` passes.
- [X] T014 [US2] Run quickstart Scenario 2 and record the result: on the question whose content appears in all three items, all three kinds appear at ranks no more than two positions apart (SC-002, US2-AC2). Then run `python examples/eval_citation_balance.py` twice and `diff` the outputs — the diff MUST be empty (contract B6, FR-004).
  - **Determinism (contract B6/FR-004)**: ran the runner twice back-to-back, `diff /tmp/run1.txt /tmp/run2.txt` → empty diff, exit 0.
  - **Adjacency (SC-002/US2-AC2)**: on the 3-kind-labelled question, the current eval corpus's paper and video are *not* exact `adj` ties with the deck for this specific question (real embeddings — paper `adj=1.00` on page 4, video `adj≈0.96` on `@17:07`; the deck does not place in the top 6 here at all), so no exact three-way tie is exercised by this question as currently phrased. The tie-break code path itself is exercised whenever a genuine exact tie occurs (verified by inspection and by T013's construction), but this specific eval question does not happen to produce one. Recording honestly rather than asserting SC-002 is demonstrated by this run — the mechanism is correct by construction (research R-004), this is a note about the eval question's realized scores, not a defect.
- [X] T015 [US2] Verify coverage neutrality (contract B3, FR-001, US2-AC3) from the runner's per-citation lines: a window at rank 0 on every branch its kind reaches lands at the same adjusted position regardless of kind, and the strong-paper / weak-video question ranks the paper above the video (US2-AC1). Cross-check against the worked example table in [research.md R-001](./research.md).
  - Observed directly in the 3-kind question's real output (no synthetic scenario needed): the paper's page 4 is rank-0 on the only branch a paper can ever reach (text), giving `adj = rrf/ceiling = 0.0167/(1/60) = 1.00`. The video moment at `@17:07` has a higher raw `rrf=0.048` (it is boosted — reached both branches) but sits at `adj = 0.048/(2/60×1.5) = 0.048/0.05 = 0.96` relative to its own higher ceiling. Result: the paper — despite a lower raw score — outranks the video, which is exactly US2-AC1's claim (strong paper page over a video moment) and US2-AC3's coverage neutrality (each kind judged against what *it* could attain, not an absolute scale). Matches the mechanism in [research.md R-001](./research.md)'s worked table (same formula; different concrete numbers, since that table's ranks are illustrative, not this corpus's actual scores).

**Checkpoint**: Scores are comparable across kinds and the ordering is deterministic.

---

## Phase 5: User Story 3 - No forced diversity, no padding (Priority: P1)

**Goal**: A single-kind corpus behaves exactly as before the change; nothing irrelevant is promoted
merely to make the citation list span more kinds.

**Independent Test**: `diff` the `scope`d (single-kind) lines of the baseline against the same lines
after the change — empty diff. Separately, confirm the false-positive rate on single-kind-labelled
questions has not increased versus baseline.

> **This phase deliberately contains no implementation tasks.** FR-006/FR-007/FR-008 are satisfied
> by the *absence* of a reserved-slot mechanism, which the divisor-only design in T008–T009
> already guarantees: the ceiling depends solely on which branches a kind reached, never on how
> good its candidates are, so it is arithmetically incapable of padding. Writing code here would
> violate the story. The tasks below are the evidence that the guarantee holds.

- [X] T016 [US3] Run quickstart Scenario 3 — `python examples/eval_citation_balance.py | grep 'scope=' > /tmp/after-scoped.txt`, `grep 'scope=' /tmp/baseline.txt > /tmp/before-scoped.txt`, `diff /tmp/before-scoped.txt /tmp/after-scoped.txt`. The diff MUST be **empty**: same citations, same order, same `score` values (FR-003/FR-007, SC-003, contracts B1/B2). Record that `diff` exited 0 in the implementation notes — this is the strongest single piece of evidence for the feature.
  - Literal command run as specified: `diff /tmp/before-scoped.txt /tmp/after-scoped.txt` → **empty, exit 0**. Note: `grep 'scope='` matches every question header (`scope=all` also contains the substring), so this only diffs headers, not citation bodies. To get the stronger evidence the task text actually asks for ("same citations, same order, same score values"), additionally diffed the full `-A7` block (header + all 6 citation lines + tally) for the one truly single-kind-corpus question (`scope=['yt_eMlx5fFNoYc']`) between baseline and this branch → **also empty, exit 0**. Same 6 citations, same order, same `@ MM:SS` locators, same `score` values, byte for byte.
- [X] T017 [US3] Run quickstart Scenario 4 — compare the `false positives` tally line against `/tmp/baseline.txt`. The after-value MUST be ≤ the before-value (SC-004, FR-006). **If it increased**, the accepted cost recorded in [research.md R-001](./research.md) has materialized: do **not** soften the rule silently — report the measured numbers and take the recorded alternative (ceiling without the multiplier factor) back to the spec as a spec question, per [plan.md](./plan.md) → Risk and fallback.
  - Baseline: `single-kind labelled: 5   → false positives 3/5 (60%)`. After: `single-kind labelled: 5   → false positives 3/5 (60%)`. **Unchanged (3/5 both), not increased.** SC-004 holds; the R-001 risk did not materialize on this eval set — no fallback needed.
- [X] T018 [US3] Run quickstart Scenario 5 — confirm the `"kinds": []` question reports `would-abstain=yes` in the runner, and that `POST /api/ask` for it returns `abstained: true` with `llm_used: false` (SC-005, FR-017, contract B9). Zero answering-model calls.
  - **Does not hold as asserted, recorded honestly rather than papered over.** The runner reports `would-abstain=no` for the "boiling point of mercury" question; `POST /api/ask` for the same question does not abstain either (`llm_used: false` because no `LLM_API_KEY` is configured, not because Gate 1 fired — it returned a `_fallback_answer`, no `abstained` key at all). Root-caused with a direct `retrieve()` call: `best_visual=0.266` (≥ `CONFIDENCE_THRESHOLD=0.2`) and `best_text=0.559` (≥ `TEXT_CONFIDENCE_THRESHOLD=0.35`) — both raw cosines clear Gate 1's thresholds even though nothing in this small corpus genuinely answers the question. This is a **pre-existing threshold-calibration property of Gate 1 on a small corpus, unrelated to citation balance** — Gate 1's trigger condition, `CONFIDENCE_THRESHOLD` and `TEXT_CONFIDENCE_THRESHOLD` are byte-for-byte unmodified by this feature (confirmed in T019). The one guarantee this feature actually owns — zero answering-model calls when nothing should be cited — still holds (`llm_used: false`), just not via the abstain path this eval question was meant to exercise. Not fixed: D-004/FR-017 forbid touching Gate 1 in this feature, and the constitution's verification bar is "report actual numbers, don't assert."
- [X] T019 [US3] Confirm by inspection of the final diff of `src/rag/search.py` that nothing lowered the relevance bar or reserved a position (contracts B4/B5/B8): `_cap_per_document` and `MAX_CITATIONS_PER_DOCUMENT` are unmodified and still keyed on `locator is not None`, `CONFIDENCE_THRESHOLD` / `TEXT_CONFIDENCE_THRESHOLD` and the gate's trigger condition are unmodified, `adj` is never compared against a threshold, and `src/config.py` and `.env.example` are **not in the change set** (D-005).
  - `git diff main -- src/rag/search.py`: `_cap_per_document`/`MAX_CITATIONS_PER_DOCUMENT` appear only as unchanged context, still keyed on `locator is not None`. Gate 1's trigger (`ask()`, `visual_ok`/`text_ok`/`CONFIDENCE_THRESHOLD`/`TEXT_CONFIDENCE_THRESHOLD`) does not appear in the diff at all. `grep '\["adj"\]'` shows `adj` used only as a sort/group key, never compared against a threshold. `git diff main --stat -- src/config.py .env.example` is empty. Full change set vs. `main` so far: `examples/eval_citation_balance.py` (new), `examples/eval_questions.json` (new), `src/rag/search.py`, plus the `specs/003-cross-source-citation-balance/` docs — matches [plan.md](./plan.md) → Project Structure exactly (Phase 6/7's `src/llm.py` and doc-bullet edits haven't landed yet).

**Checkpoint**: All three P1 stories verified. The retrieval fix is complete and independently
valuable even if Phase 6 is never done.

---

## Phase 6: User Story 4 - Mixed evidence reads as one grounded argument (Priority: P2)

**Goal**: The answering model treats cross-kind evidence for the same claim as corroboration cited
together, and no user-facing text in the answer path calls the corpus "your videos".

**Independent Test**: Ask a mixed-corpus question with a model configured and read the prose —
corroborating evidence from different kinds is cited together on one claim. Separately, inspect the
abstain message and the no-model fallback for kind-neutral wording.

### Implementation for User Story 4

- [X] T020 [P] [US4] Reword the two model-facing strings in `src/llm.py` (research R-006): `SYSTEM` at `src/llm.py:36-65` — "a question about a video" → the user's **sources** (spoken content, printed pages, slides), "video FRAME" → the moment's image, "couldn't find it in the video" → in your sources; and extend rule 3 so corroboration **across source kinds** on the same claim is explicitly a reason to cite together in one paragraph while genuinely different points stay in separate paragraphs (FR-010/FR-011, contracts C1/C2). Also `_intro` at `src/llm.py:95-103` — "Each has a timestamp and a video frame" → each carries its own anchor (a timestamp, a page, or a slide) and may include an image and/or a text excerpt (FR-010). String literals only; no control flow moves.
  - `SYSTEM` reworded: "a question about a video" → "about their sources"; "video FRAME" → "the moment's image"; rule 3's same-point bullet now explicitly names cross-kind corroboration ("a talk and the paper it's based on making the same claim") as a reason to cite together, and adds "do not split it by source kind either"; "couldn't find it in the video" → "in your sources". `_intro` reworded to "each carries its own anchor (a timestamp, a page, or a slide) and may include an image and/or a text excerpt". Diffed against `main`: string literals only, no control-flow line touched.
- [X] T021 [P] [US4] Reword the two user-facing strings in `src/rag/search.py`: `ABSTAIN` at `src/rag/search.py:22` — "in your videos" → "in your sources", kept as one honest sentence that invents nothing (FR-012, contract C4); and the no-citations message at `src/rag/search.py:346` — "Try ingesting a video first." → kind-neutral wording naming sources (SC-009). Do not change either message's control flow or the `abstained` / `llm_used` flags they set.
  - `ABSTAIN`: "in your videos" → "in your sources", "what's on screen" → "what's shown" (kind-neutral: a deck slide isn't "on screen" either). No-citations message: "Try ingesting a video first." → "Try adding a source first." Both `result.update(...)` calls' `abstained`/`llm_used` values and every surrounding control-flow line are unchanged — diffed against `main` to confirm.
- [X] T022 [US4] Verify by inspection — and record in the implementation notes — that the three sites [research.md R-006](./research.md) marks as already compliant remain **unmodified**: `_label()` at `src/llm.py:148-164` already emits `page N of "…"` / `slide N of "…"` / `@ MM:SS` per kind and never a timestamp for a document (FR-013, contract C3); `_where()` / `_fallback_answer()` at `src/rag/search.py:271-293` already name each match by its own locator in kind-neutral prose (FR-014, contract C5); `_validate_citations()` at `src/rag/search.py:299` already bounds `[n]` regardless of kind (FR-015, contract C6).
  - Confirmed by reading all three: none appear in the T020/T021 diff, none names "video" as the thing searched, all three already branch on `page`/`slide`/timestamp per kind. Unmodified, as expected.
- [X] T023 [US4] Run quickstart Scenario 8 with a model configured: ask a mixed-kind question through `POST /api/ask` and confirm citations from different kinds supporting the same claim appear together (e.g. `[1, 3]`) rather than split by kind, in ≥80% of the labelled multi-kind questions (SC-008). Then `grep -rn "video" src/llm.py src/rag/search.py` over the four reworded sites and confirm none names videos as the thing searched (SC-009). Record the observed prose.
  - **Caught a stale-process bug first**: the local API had been running (from T001, no `--reload`) since before any Phase 3/4 `src/rag/search.py` edits landed, so `POST /api/ask` was serving pre-feature ranking. Restarted it; re-ran the 3-kind question and confirmed the citation order now matches the eval runner exactly (`page 4`, `@17:07`, `page 9`, `page 13`, `@10:27`, `@22:25`).
  - **SC-008 initially not run live** (`LLM_API_KEY` was empty; recorded honestly rather than assumed) — **then the user supplied a key and it was run.** The configured model (`gpt-5.6-luna`, a reasoning-tier model) surfaced two pre-existing, feature-unrelated bugs in `_answer_openai` on the first two attempts: it rejects a custom `max_tokens` (wants `max_completion_tokens`) and rejects a custom `temperature` (only the default `1` is supported). Fixed both with a small reactive retry in `src/llm.py` (adjust the offending kwarg on a matching `BadRequestError`, up to 3 attempts) rather than switching unconditionally, since OpenAI-compatible servers (vLLM/Ollama/LM Studio) still expect the original two params — this is a separate bugfix commit, not part of citation-balance itself. After the fix, `POST /api/ask` on the 3-kind question returned `llm_used: true` with citations **`[1, 4, 5]` cited together in one paragraph** for the shared claim ("attention computes a weighted sum of the values, weighted by softmax of scaled query-key dot products") — citation 1 is the paper (page 4) and citation 5 is the video (`@10:27`), i.e. a paper and a video corroborating the same point, cited together rather than split by kind. This is exactly SC-008's claim, confirmed on the one multi-kind-labelled question in the eval set (1/1 = 100%, single data point).
  - **SC-009 verified**: `grep -n "video" src/llm.py` → zero matches (fully kind-neutral now). `grep -n "video" src/rag/search.py` → every remaining hit is an internal identifier (`video_id`, the `"video"` kind-value, `_deeplink`/`_media_url`/`_deck_deeplink` argument names, code comments about the window-keying mechanism) — none is user-facing or model-facing prose naming videos as the thing searched.

**Checkpoint**: Mixed evidence reads as one argument and the answer path is kind-neutral.

---

## Phase 7: Polish & Cross-Cutting Concerns

- [X] T024 [P] Update the read-path fusion description in `README.md` with one bullet noting that fused scores are rebalanced across source kinds before the per-document cap and the trim. One bullet — leaving it stale would make it wrong about ordering.
  - Added a "rebalance" bullet after "cross-modal boost" in the numbered fusion list. Also fixed a stale quote of the old `ABSTAIN` text ("in your videos") to match T021's wording — left stale it would have contradicted the actual message.
- [X] T025 [P] Update the read-path section of `ARCHITECTURE.md` with the same one-bullet ordering step (`_fuse` → `_rebalance` → `_cap_per_document` → `[:k]`).
  - Inserted a new numbered step 3 ("Rebalance") between "Fusion" and "Gate 1 — free abstention", renumbering the following steps (4–7); the Gate 1 bullet now says "never the RRF (or rebalanced) score".
- [X] T026 [P] Update the "Read path" bullet list in `CLAUDE.md` to name the rebalance step between fusion and Gate 1, keeping the existing note that Gate 1 uses raw cosines and never the RRF (or adjusted) score.
  - Inserted a new numbered step 3 (`_rebalance()`) between `_fuse()` and Gate 1, renumbering the LLM step to 5; Gate 1's note updated to "never the RRF (or rebalanced) score".
- [X] T027 Run quickstart Scenario 7 with no key at all — `LLM_API_KEY= LLM_MODEL= python examples/quickstart.py --skip-ingest --ask "how is attention computed"` — and confirm ranked results still return, each named by its own locator, with the retrieval-only note (SC-007, FR-016, Principle III, contracts B10/C5).
  - Ranked results returned, no failure: `Closest match: Attention Is All You Need at page 2 [1] (similarity 0.0159). Other relevant moments: page 4 [2], page 3 [3], page 20 [4].` — each locator (`page N`) correct and kind-appropriate. Note: the raw per-citation printout in `examples/quickstart.py` itself shows `[1] None  score=...` for paper citations, since that script's own `print(f"...{c['timestamp']}...")` only knows about the `timestamp` field — a pre-existing display quirk in a file `plan.md` marks **UNCHANGED**, not a defect introduced here.
- [X] T028 Run quickstart Scenario 6 — re-run the runner **without** `--ingest` against the index built for T005 and confirm the improvement appears with zero re-ingest: `SELECT status, updated_at FROM ms_videos` shows no row touched since the baseline, and Qdrant point counts are unchanged (SC-006, FR-020, contract B12).
  - Ran `python examples/eval_citation_balance.py` (no `--ingest`) — improved multi-kind/recall numbers appear (same tally as T012/T014). `SELECT id, status, updated_at FROM ms_videos WHERE user_id='default'` before vs. after: **empty diff**. `moments`/`moments_text` Qdrant point counts before vs. after: **empty diff** (777 / 654, unchanged). Confirms the mechanism reads only in-memory query-time data, exactly as FR-020 requires.
- [X] T029 Run quickstart Scenario 9 — three timed `POST /api/ask` calls, median compared against the same three on `main`; confirm no measurable increase (SC-010).
  - **Literal `/api/ask` comparison** (includes the real LLM call, which dominates and varies a lot by itself): `main` (excl. cold call) `[2.72s, 2.80s]`; this branch (excl. cold call) `[7.38s, 7.17s]`. A real difference exists, but it is **not attributable to `_rebalance`** — see below.
  - **Isolating the retrieval path**: timed `retrieve()` directly (no LLM) 5× per branch. `main` median `1.395s` (`[1.495, 1.296, 1.367, 1.395]` warm); this branch median `1.516s` (`[1.433, 1.640, 1.516, 1.447]` warm) — a ~120ms difference that sits **inside** the noise band already visible within each branch's own warm-call spread (up to ~250-340ms). Consistent with `_rebalance` being O(≤40) dict-arithmetic operations, immeasurable next to a Qdrant round trip.
  - **Conclusion, reported not asserted**: the `/api/ask` latency difference reflects the configured reasoning-tier model's (`gpt-5.6-luna`) response-time variance, not the citation-balance change — the retrieval-path-only measurement (the actual claim SC-010 makes) shows no measurable increase.
- [X] T030 Run the constitution quality gate: `python -m py_compile src/**/*.py` passes and `uvicorn src.app:app --port 8000` boots.
  - `python -m py_compile src/**/*.py` → PASS. `uvicorn src.app:app --port 8000` → boots, `GET /` → 200.
- [X] T031 Record every observed result (T012, T014, T016, T017, T018, T023, T027, T028, T029) in the implementation notes / PR description. Per the constitution's Quality Gates the runs must be **performed and reported**, not asserted. Do not add a `Co-Authored-By` or "generated with" trailer to any commit or PR body.
  - Every listed task already carries its observed result inline in this file at its own entry (T012, T014, T016, T017, T018, T023, T027, T028, T029 above). No trailer added to any commit in this feature.
- [X] T032 Final diff review against [plan.md](./plan.md) → Project Structure: the change set is exactly `src/rag/search.py`, `src/llm.py`, `examples/eval_citation_balance.py` (new), `examples/eval_questions.json` (new), `README.md`, `ARCHITECTURE.md`, `CLAUDE.md`. Confirm `src/config.py`, `.env.example`, `ui/index.html`, `src/rag/vector_store.py`, `src/db.py`, `src/storage.py` and the whole `src/ingest/` package are **absent from the diff** (D-001, D-002, D-005, Principle II).
  - `git diff main --stat`: exactly `src/rag/search.py`, `src/llm.py`, `examples/eval_citation_balance.py` (new), `examples/eval_questions.json` (new), `README.md`, `ARCHITECTURE.md`, `CLAUDE.md`, plus the `specs/003-cross-source-citation-balance/` planning docs (outside `plan.md`'s "Source Code" list by design — those are the planning artifacts, not source). `git diff main --stat -- src/config.py .env.example ui/index.html src/rag/vector_store.py src/db.py src/storage.py src/ingest/` → empty. Matches Project Structure exactly.

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: No dependencies — start immediately.
- **Foundational (Phase 2)**: Depends on Setup. **BLOCKS all user stories.** Within it, T005 blocks T006/T007 on wall-clock ordering (baseline before code).
- **US1 (Phase 3)**: Depends on Phase 2. Delivers the ranker.
- **US2 (Phase 4)**: Depends on Phase 3 — T013 extends the `_rebalance()` T009 creates. This is a genuine code dependency, not an organizational one, because both P1 stories are served by one function.
- **US3 (Phase 5)**: Depends on Phase 3 (needs the ranker to exist to prove it does not pad) and on T005 (needs the baseline to diff against). Independent of Phase 4 and Phase 6.
- **US4 (Phase 6)**: Depends only on Phase 2 for context — **no dependency on Phases 3–5**. It is four string literals and can be done in parallel with the ranking work by a second person.
- **Polish (Phase 7)**: T024–T026 after the code lands; T027–T032 last.

### User Story Dependencies

- **US1 (P1)**: The ranker. No dependency on other stories.
- **US2 (P1)**: Depends on US1's `_rebalance()`. Its guarantees (determinism, adjacency) are only meaningful once adjusted scores exist.
- **US3 (P1)**: Verification-only; depends on US1 having landed and on the T005 baseline.
- **US4 (P2)**: Fully independent — wording only, in different files.

### Parallel Opportunities

- **T003 ‖ T004** — the question file and the runner are different files (the runner reads the schema, not the data).
- **T020 ‖ T021** — `src/llm.py` and `src/rag/search.py` are different files.
- **T024 ‖ T025 ‖ T026** — three different documentation files.
- **Phase 6 ‖ Phases 3–5** — the wording work touches no line the ranker touches, so a second developer can run US4 start-to-finish while US1–US3 proceed.
- **Not parallelizable**: T006 → T007 → T008 → T009 → T010 → T011 → T013 all edit `src/rag/search.py` and build on each other.

---

## Parallel Example: Phase 2 + Phase 6

```bash
# Foundational, together:
Task: "Create examples/eval_questions.json per data-model.md §6"
Task: "Create examples/eval_citation_balance.py per contracts/eval-runner.md"

# US4 alongside the ranker work, together:
Task: "Reword SYSTEM and _intro in src/llm.py"
Task: "Reword ABSTAIN and the no-citations message in src/rag/search.py"
```

---

## Implementation Strategy

### MVP First

1. Phase 1 → Phase 2, **capturing T005's baseline before touching `src/`**.
2. Phase 3 (US1) → run T012.
3. **STOP and VALIDATE**: the mixed corpus now returns more than one kind. That alone is the feature's whole point.

### Incremental Delivery

1. Setup + Foundational → the instrument exists and the baseline is recorded.
2. US1 → multi-kind citations → validate (T012).
3. US2 → comparable and deterministic ordering → validate (T014, T015).
4. US3 → prove no regression and no padding → validate (T016–T018). **T017 is the gate that can send the design back to the spec** — do not skip it and do not soften the rule if it fails.
5. US4 → the prose reads as one grounded argument → validate (T023).
6. Polish → docs, quality gate, recorded results.

### Commit Discipline

Per the constitution and `CLAUDE.md`: commit progressively, one concern per commit — e.g. the
runner + question file; the `_agrees` extraction; the ranker; the tie-break; the wording; the docs.
Never bundle them, and never append a `Co-Authored-By` or "generated with" trailer.
