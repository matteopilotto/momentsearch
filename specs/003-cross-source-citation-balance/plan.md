# Implementation Plan: Cross-Source Citation Balance

**Branch**: `003-cross-source-citation-balance` (working branch: `feat/cross-source-citation-balance`) | **Date**: 2026-07-29 | **Spec**: [spec.md](./spec.md)

**Input**: Feature specification from `specs/003-cross-source-citation-balance/spec.md`

## Summary

A paper can score on one retrieval branch; a video scores on two *and* earns the agreement
multiplier. The ceilings are `1/RRF_K`, `2/RRF_K` and `3/RRF_K` for paper, deck and video — so at
equal true relevance a video's fused score is up to **3×** a paper's, and with `TOP_K = 6` the
non-video kinds are ranked out before the answering model sees them. That is the whole bug, and it
is arithmetic in two lines at the end of `_fuse()`.

The fix is one new function. After fusion, each window's score is divided by the ceiling attainable
by **its kind in this query** — where coverage is *observed* from the result set (the union of the
kind's `modalities`, times the multiplier if any of its windows earned it) rather than declared in a
per-kind table. Ordering then runs on that adjusted score; the citation payload keeps reporting the
unadjusted one.

Everything the spec demands falls out of that single property — the divisor is a **positive per-kind
scalar**:

- **Within-kind order is preserved exactly** (FR-003) because `a > b ⟹ a/c > b/c`. Not "carefully
  preserved" — provably unchanged.
- **A single-kind corpus is byte-identical** (FR-007/SC-003) because one scalar divides everything,
  and `score` still reports `rrf`.
- **Talk, paper and deck of the same content tie at `adj = 1.0`** (SC-002) — adjacent ranks, and the
  cross-kind tie-break makes that deterministic.
- **Nothing can pad** (D-003/FR-006) because the divisor depends only on which branches a kind
  reached, never on how good its candidates are.
- **No new constant exists.** `RRF_K` and `CROSS_MODAL_BOOST` already do the work and cancel out of
  the ratio, so `src/config.py` and `.env.example` are untouched (D-005).
- **A fourth source kind inherits the behavior with zero new code** (D-006), because no kind is
  named anywhere in the mechanism.

The rest of the change is small and mechanical: FR-002 is discharged by extracting the *existing*
agreement predicate into a named helper and rewording its comment — the boosted set is provably
identical; four string literals in the answer path stop calling the corpus "videos" and start
telling the model to cite cross-kind corroboration together; and FR-023–025 add a labelled question
file plus a thin runner under `examples/` that measures kind recall and false positives off the
**citation list**, with no model call and no test framework.

Three sites the spec's requirements point at need **no change at all**, verified by inspection and
recorded in [research.md R-006](./research.md): `_label()` already emits a page/slide/timestamp
anchor per kind (FR-013), `_where()`/`_fallback_answer()` already name each match by its own locator
in kind-neutral prose (FR-014), and `_validate_citations()` already bounds `[n]` regardless of kind
(FR-015).

## Technical Context

**Language/Version**: Python 3.11+

**Primary Dependencies**: **No new dependency of any kind.** The change uses `qdrant-client` results
already in memory, plus stdlib `json`/`argparse` for the evaluation runner.

**Storage**: **Nothing is written.** No DDL, no migration, no Qdrant payload field, no new
collection, no backfill. Every input to the mechanism (`kind`, `locator`, `modalities`, per-branch
ranks) is computed per query from points that already exist — which is what makes FR-020/SC-006 true
by construction rather than by a migration step.

**Testing**: No test suite and no linter in this repo (constitution → Quality Gates). Verification is
app boots + `python -m py_compile src/**/*.py` + an actual run of
[quickstart.md](./quickstart.md), with observed output recorded. **Scenario 0 — the pre-change
baseline — must be captured on `main` before any code lands**, because SC-003 and SC-004 are
before/after comparisons.

**Target Platform**: Linux container (one image, four entrypoints); deployed on Fly.io.

**Project Type**: Multi-tenant web service + Prefect worker, single `src/` package.

**Performance Goals**: No measurable latency change (SC-010). Rebalancing is two passes over at most
`2 × BRANCH_TOP_K = 40` windows of dict arithmetic — no retrieval, no I/O, no model call.

**Constraints**: Read path only (D-001). Citation payload frozen (D-002/FR-021). Relevance bar
unmoved (D-003). Gate 1's trigger condition untouched (D-004/FR-017). No new env knob and no new
tuning constant (D-005). One kind-neutral rule, no per-kind branches (D-006). Per-document cap
survives and still applies to documents only (D-007/FR-009). Retrieval stays keyless (Principle III).

**Scale/Scope**: 2 source files changed (`src/rag/search.py`, `src/llm.py`), 2 new files under
`examples/`, 3 doc files touched. ~70 net new lines of Python, of which ~25 are the ranker. Zero new
dependencies, endpoints, columns, collections, knobs, or services.

**Accepted costs, recorded** (from [research.md](./research.md)):

1. **R-001** — a video window that reached only *one* branch is scaled down relative to a paper that
   reached its only branch at a comparable rank (adjusted 0.33 vs 0.76 at the current defaults).
   This is the direct consequence of the rule US2 acceptance 3 mandates, it is bounded by the
   per-document cap and by the adaptive ceiling, and **SC-004 in the evaluation run is the gate that
   decides whether it is acceptable** (see Risk and fallback).
2. **R-003** — on a mixed-kind list the displayed `score` no longer decreases monotonically, because
   ordering uses a quantity the frozen payload does not carry. Exporting the adjusted score would
   break SC-003 and D-002; UI work is Out of Scope. Recorded, not fixed.

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

**Initial evaluation (pre-Phase 0)** — all five gates pass; no Complexity Tracking entries needed.

- [x] **I. Simplicity First** — One new function, one extracted predicate, four reworded strings.
      **No new configuration knob and no new tuning constant at all**: the ceiling is built from
      `RRF_K` and `CROSS_MODAL_BOOST`, which already exist, so `src/config.py` and `.env.example` are
      not in the change set (D-005). A per-kind coverage table, a reserved-slot allocator, and a
      per-kind system prompt were each rejected as unrequested surface area (research R-001, R-006).
      The evaluation set is a JSON file and a ~90-line script — no test framework, no CI job (FR-025).
- [x] **II. Surgical Changes** — Every changed line traces to an FR. Inside `_fuse()` only two things
      move: one recorded boolean and the final `sort` line. `_cap_per_document`, `MAX_CITATIONS_PER_DOCUMENT`,
      `CROSS_MODAL_BOOST`, `FUSION_WINDOW_S`, both confidence thresholds, the window-keying logic,
      the best-hit-per-modality logic, `_label`, `_where`, `_fallback_answer`, `_validate_citations`,
      `vector_store.py`, `db.py`, `storage.py`, the whole ingest package and `ui/index.html` are
      **not modified at all**.
- [x] **III. Retrieval Stays Keyless (NON-NEGOTIABLE)** — The mechanism is arithmetic on scores CLIP
      and bge produced locally. No key becomes required for search, fusion, ranking, or the fallback
      answer; the reworded strings are prompt text, which only matters when a model is *already*
      configured. The evaluation runner calls `retrieve()` and never `ask()`, so the metric itself is
      computable with no model (FR-023). `_fallback_answer` still covers the no-LLM case, unchanged.
- [x] **IV. Multi-Tenancy Everywhere (NON-NEGOTIABLE)** — Nothing is stored, so no key or row is
      minted. Every window entering the ranker came from a `user_id`-filtered `vector_store.search` /
      `search_text`; rebalancing reads only those windows and introduces no query, no join, and no
      cross-tenant read. The eval runner passes an explicit user id through the same path.
- [x] **V. Heavy Work Stays Out of the API Process** — Rebalancing is O(≤40) dict arithmetic inside a
      request that already does two vector searches; it schedules nothing and adds no I/O. No ingest,
      Prefect, or worker code is touched.

**Post-Phase 1 re-evaluation** — re-checked against [research.md](./research.md),
[data-model.md](./data-model.md), [contracts/](./contracts/) and [quickstart.md](./quickstart.md):
**all five gates still pass**, and no design decision introduced a violation. Four points worth
recording:

- **The one deliberate rewrite of working code is `_fuse()`'s final sort**, moved into `_rebalance()`.
  FR-002 additionally requires the agreement rule be *restated* kind-neutrally — discharged by
  extraction, not by an edit, so the boosted set is identical by construction rather than by
  argument (research R-002). Scenario 3's empty diff is the gate that proves the video path is
  undisturbed, exactly as feature 002 used SC-009.
- **The cross-kind tie-break is more than a sort key, and that is required, not gold-plating.** A
  single composite key would reorder same-kind ties (FR-003/FR-004 forbid it), and "identity across
  kinds, insertion order within a kind" is not a total order in general — so it is applied inside
  exact-tie runs, where it is well defined (research R-004). ~8 lines. Ties are now *likely* rather
  than rare: SC-002's designed outcome is three kinds at `adj = 1.0`.
- **No UI change.** A citation reads exactly as it does today (contract A), so `ui/index.html` stays
  out of the diff — unlike feature 002, where the citation shape itself changed. The monotonicity
  wart in R-003 is recorded rather than fixed, per Out of Scope.
- **Docs are touched, and that is traceable, not adjacent.** `README.md`, `ARCHITECTURE.md` and
  `CLAUDE.md` each describe the read path's fusion steps in enough detail that leaving them stale
  would make them wrong about ordering. Each edit is one bullet.

## Project Structure

### Documentation (this feature)

```text
specs/003-cross-source-citation-balance/
├── plan.md                     # This file
├── research.md                 # Phase 0 — R-000..R-008, every unknown resolved
├── data-model.md               # Phase 1 — window/coverage/adjusted score, question file, metrics
├── quickstart.md               # Phase 1 — runnable validation, Scenario 0 first (SC-001..SC-010)
├── contracts/
│   ├── ranking-contract.md     # frozen citation payload + B1..B13 ranking guarantees + C1..C6
│   └── eval-runner.md          # runner CLI, behavioural contract, output format
├── checklists/requirements.md  # (existing)
├── spec.md                     # (existing)
└── tasks.md                    # Phase 2 — created by /speckit-tasks, NOT by this command
```

### Source Code (repository root)

```text
src/
├── rag/
│   └── search.py               # CHANGED  _agrees() helper (FR-002), w["boosted"], _rebalance()
│                               #          (adj + stable order + cross-kind tie-break), ABSTAIN and
│                               #          the no-citations message reworded
│   └── vector_store.py         # UNCHANGED
├── llm.py                      # CHANGED  SYSTEM + _intro(): "sources" not "a video"; cross-kind
│                               #          corroboration cited together. _label() UNCHANGED
├── config.py                   # UNCHANGED — no new knob, no new constant (D-005)
├── db.py, storage.py, jobs.py, dispatcher.py, api/, ingest/   # UNCHANGED
examples/
├── eval_citation_balance.py    # NEW      thin runner: retrieve() → kinds, recall, false positives
├── eval_questions.json         # NEW      labelled corpus + questions (incl. the 3 regression cases)
└── quickstart.py               # UNCHANGED
ui/index.html                   # UNCHANGED — citation payload is frozen
.env.example                    # UNCHANGED — this feature introduces no env knob
README.md, ARCHITECTURE.md, CLAUDE.md   # CHANGED  one read-path bullet each (ordering step)
```

**Structure Decision**: The existing single-`src/`-package layout is kept unchanged. This is a
read-path-only feature (D-001), so the entire behavioural change lands in `src/rag/search.py` with a
wording-only companion in `src/llm.py`; the evaluation set lives beside the existing
`examples/quickstart.py`, which is the precedent for a runnable, dependency-free script in this repo.
No new module, directory, service, endpoint, or deployment.

## Risk and fallback

One risk is real enough to plan for. Under the mandated normalization a one-branch video window is
scaled down relative to a one-branch paper window (accepted cost 1 above), which could raise the
false-positive rate SC-004 requires *not* to increase.

- **Detection**: Scenario 4 of [quickstart.md](./quickstart.md) — the runner prints the
  false-positive line, compared against the Scenario 0 baseline from `main`.
- **If it regresses**: do not soften the rule silently. The recorded alternative from
  [research.md R-001](./research.md) is to build the ceiling from observed branch coverage **without**
  the multiplier factor (papers scaled ×2 rather than ×3). That trades a residual cross-kind
  advantage for the boosted windows — a partial FR-001 violation — so it is a **spec question**, not
  an implementation choice: report the measured numbers and take it back to the spec.

## Complexity Tracking

> **Fill ONLY if Constitution Check has violations that must be justified**

No violations. All five gates pass at both checkpoints; the table is intentionally empty.
