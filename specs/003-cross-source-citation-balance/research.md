# Phase 0 Research: Cross-Source Citation Balance

**Feature**: 003-cross-source-citation-balance | **Date**: 2026-07-29 | **Spec**: [spec.md](./spec.md)

Every unknown is resolved here. The spec's Clarifications session already fixed the *shape* of the
answer (pure score normalization, strict within-kind preservation, citation-list metric, identity
tie-break, committed runner); this document fixes the *mechanism* and records what was rejected.

---

## R-000 — The measured baseline: where the imbalance actually comes from

**Finding**: The handicap is entirely produced by two lines at the end of `_fuse()` in
[src/rag/search.py:93-104](../../src/rag/search.py#L93-L104):

```python
w["rrf"] = (w["frame"]["rrf"] if w["frame"] else 0.0) + (w["text"]["rrf"] if w["text"] else 0.0)
if w.get("locator") is None and {"frame", "text"} <= w["modalities"]:
    w["rrf"] *= CROSS_MODAL_BOOST
```

With `RRF_K=60`, `CROSS_MODAL_BOOST=1.5`, `BRANCH_TOP_K=20`, `TOP_K=6`, the **maximum attainable**
fused score per kind is:

| Kind  | Branches its evidence can score on | Earns the agreement multiplier? | Ceiling      | Ceiling ÷ paper |
|-------|-----------------------------------|--------------------------------|--------------|-----------------|
| video | frame + text                      | yes (`locator is None`)         | `3 / RRF_K` = 0.0500 | ×3 |
| deck  | frame + text                      | no (has a `locator`)            | `2 / RRF_K` = 0.0333 | ×2 |
| paper | text only                         | no (never fills the frame slot) | `1 / RRF_K` = 0.0167 | ×1 |

A paper's **best possible** score (0.0167) is below a video's score at frame rank 5 + text rank 5
(0.0462). With `TOP_K = 6` and the per-document cap being the only other filter, a corpus with a
handful of two-branch videos fills the slate before any paper is considered. This is the structural
cause the spec describes, and it is arithmetic, not a bug.

Note the text branch **already interleaves kinds**: `moments_text` holds transcript chunks, paper
chunks and deck text in one collection, ranked together. So *within one branch*, ranks are already
cross-kind comparable. The whole distortion is the sum-over-branches and the multiplier.

**Consequence for the design**: neutralizing the two ceilings above is necessary *and sufficient*.
Nothing else in the read path treats kinds unequally.

---

## R-001 — Mechanism: per-kind ceiling normalization (the chosen fix)

**Decision**: After fusion, divide each window's fused score by the **ceiling attainable by its
kind in this query**, producing an internal `adj` score used only for ordering and selection:

```
adj(w) = w.rrf / ceiling(kind(w))

ceiling(k) = (|branches observed for kind k| / RRF_K) × (CROSS_MODAL_BOOST if any window of
                                                         kind k earned the multiplier else 1.0)
```

where *branches observed for kind k* is the union of `w["modalities"]` over the windows of that
kind in the current result set, and *earned the multiplier* is the existing agreement predicate.

Worked example at the current defaults:

| Window                                   | `rrf`   | ceiling | `adj` |
|------------------------------------------|---------|---------|-------|
| video, frame rank 0 + text rank 0 (boosted) | 0.0500 | 0.0500 | 1.000 |
| deck, image rank 0 + text rank 0          | 0.0333  | 0.0333  | 1.000 |
| paper, text rank 0                        | 0.0167  | 0.0167  | 1.000 |
| video, frame rank 5 + text rank 5 (boosted) | 0.0462 | 0.0500 | 0.923 |
| paper, text rank 19                       | 0.0127  | 0.0167  | 0.759 |
| video, frame rank 0 only (no text hit)    | 0.0167  | 0.0500  | 0.333 |

**Rationale**:

1. It satisfies US2 acceptance 3 *exactly*: identical content indexed as a talk, a paper and a deck,
   all top-ranked on the branches they can reach, lands on `adj = 1.0` for all three — adjacent
   ranks, difference attributable to branch coverage eliminated (SC-002).
2. It is a **positive per-kind scalar**, so within-kind ordering is preserved *exactly and
   provably* — FR-003's strict reading. `a > b ⟹ a/c > b/c` for `c > 0`. Nothing about how a kind's
   own windows compare with one another changes.
3. **A single-kind corpus gets one scalar applied to every window** → order identical, and since the
   citation `score` field keeps reporting the unadjusted `rrf` (R-003), the citation list is
   identical in content *and* order (FR-007, SC-003).
4. It is **kind-neutral** (D-006): no kind is named anywhere in it. Coverage is *observed from the
   data*, so a fourth source kind added later is normalized correctly with zero new balance code.
5. It **needs no new constant**: `RRF_K` and `CROSS_MODAL_BOOST` already exist, and they cancel out
   of the ratio, so no new tuning surface is introduced at all (D-005, Principle I).
6. It cannot pad (D-003/FR-006): the divisor depends only on *which branches a kind reached*, never
   on how good its candidates are. A weak paper's `adj` decays monotonically with its rank
   (`RRF_K/(RRF_K+rank)`), so a weak candidate stays weak. No position is reserved for any kind.

**Adaptive-ceiling property, worth calling out**: because coverage is observed rather than declared,
the correction self-limits. If no video window in a result set earned the multiplier, the video
ceiling is `2/RRF_K` and papers are scaled up ×2, not ×3. If videos produced only frame hits for a
query, every kind's ceiling is `1/RRF_K` and the scaling is a no-op. The correction is largest
exactly where the handicap is largest.

**Alternatives considered**:

- **Static per-kind coverage table** (`{"video": 2, "deck": 2, "paper": 1}`): same arithmetic, but a
  per-kind special case — a fourth kind would need a new table entry, which D-006 forbids. It is
  also non-adaptive (always ×3 for papers, even on queries where no video earned the multiplier).
  Rejected.
- **Per-window normalization** — divide each window by the ceiling of the branches *it* hit. Makes a
  frame-only video at rank 0 tie a frame+text video at rank 0, destroying the agreement signal
  *within* the video kind. Direct FR-003 violation. Rejected.
- **Min–max / z-score over each kind's observed candidates**. Order-preserving within kind, but the
  divisor depends on candidate *quality*: a kind whose only candidate is weak gets that candidate
  normalized to 1.0 and promoted to the top of the slate. That is padding, which D-003 forbids
  outright. Rejected.
- **Neutralize the extra branch but not the multiplier** (video ceiling `2/RRF_K`): leaves a
  residual ×1.5 cross-kind advantage that a one-branch kind can structurally never earn — exactly
  what FR-001 prohibits. Rejected.
- **Reserved slots / guaranteed floor per kind**: excluded by the spec's Clarifications (Q1 → pure
  score normalization) and by FR-006. Not re-opened.
- **Index papers on the visual branch** (which would also close the gap): excluded by D-001, it
  requires re-ingest. Recorded in the spec's Out of Scope.

**Accepted cost, recorded**: a video window that reached only *one* branch is scaled down relative
to a paper that reached its only branch at a comparable rank (0.333 vs 0.759 in the table above).
This is the direct consequence of the rule the spec mandates in US2 acceptance 3 — a kind's score is
read against what that kind could attain — and it is the main risk to SC-004 (no increase in
false-positive rate). It is bounded by three things: the per-document cap (≤3 citations per paper or
deck, FR-009), the fact that a paper's `adj` still decays with its own rank, and the adaptive
ceiling above. **This is precisely what the evaluation runner measures (R-005), and SC-004 is the
gate that decides whether it is acceptable in practice.**

---

## R-002 — FR-002: restating the agreement rule kind-neutrally with zero behavior change

**Decision**: The predicate itself already contains no kind name —
`w.get("locator") is None and {"frame", "text"} <= w["modalities"]`. What names kinds is the
*comment* above it ("the boost applies only to videos"). The discharge of FR-002 is therefore to
extract the predicate into a named, kind-neutral helper and restate the comment in terms of window
structure rather than kind:

> A window keyed by a **locator** (a page, a slide) is one addressed artifact observed twice — its
> rendered image and its own text are two views of the same unit, not independent corroboration. A
> window keyed by **time** is formed when a frame and a spoken passage independently coincide at an
> instant, which is genuine agreement. The multiplier rewards the second, not the first.

**Rationale**: FR-002 requires that the restatement leave the boosted set *identical*. Extracting an
expression into a helper and calling it from the same site is provably set-identical — there is no
behavioral edit to reason about. The helper is needed anyway: R-001's ceiling has to know whether a
kind earned the multiplier, and computing that twice from an inline expression would be the kind of
duplication Principle I rejects.

**Alternatives considered**: rewriting the predicate as "both modalities and no shared locator key"
(same set, but a rewrite where a proof is required rather than obvious) — rejected; and granting
decks the multiplier under a "kind-neutral" reading (changes the boosted set, contradicting FR-002's
last sentence and reversing feature 002's D-009) — rejected.

---

## R-003 — What the citation `score` field reports after the change

**Decision**: The citation payload's `score` continues to be `round(w["rrf"], 4)` — the existing
fused score. The adjusted score is **internal**: it exists on the window dict, orders the slate, and
never reaches a citation, the API response, or the UI.

**Rationale**: D-002/FR-021 fix the payload contract, and SC-003 demands single-kind citations
"identical in content **and** order". A uniform scalar preserves order but changes every printed
number, so exporting `adj` would fail SC-003 on the *content* half. Keeping `rrf` also keeps the
field honest: `adj` is a ranking quantity, not a similarity, exactly as the spec's Key Entities say.

**Accepted cost, recorded**: on a *mixed-kind* citation list the displayed `score` values are no
longer monotonically decreasing, because the list is ordered by a quantity the payload does not
carry. The UI prints `score ${c.score}` at
[ui/index.html:415](../../ui/index.html#L415). No UI change is made — UI work is Out of Scope, and
the alternative (exporting `adj`) breaks SC-003 and the payload contract. Recorded rather than
fixed.

---

## R-004 — Deterministic ordering and the cross-kind tie-break (FR-004)

**Finding**: A naive `sort(key=lambda w: (-adj, video_id, locator_or_t))` would also reorder
**same-kind** ties, which FR-003/FR-004 forbid. Same-kind exact ties are not hypothetical: a video
at frame rank 2 + text rank 5 and one at frame rank 5 + text rank 2 produce identical sums.

A second finding: "identity across kinds, insertion order within a kind" is **not a total order** in
general (it can produce a cycle A < C by insertion, C < B < A by identity), so it cannot be
expressed as a single sort key. It has to be applied inside a tie run, where all members compare
equal on the primary key and no cycle can arise.

**Decision**: Two steps.

1. **Stable sort by `-adj`.** Python's sort is stable, so windows that tie keep the relative order
   they have today — which for same-kind ties *is* today's order (FR-003, FR-004 last sentence).
2. **Within each exact-tie run that contains more than one kind**, order the kind-groups by the
   minimum identity key `(video_id, locator if locator is not None else t)` among that group's
   members, concatenating each group internally unchanged.

Using the group's **minimum** identity — not its first member's — makes the group key independent of
the order the branches returned hits in, which is what FR-004 asks for. Same-kind members never move
relative to each other in either step.

**Rationale**: this is the smallest construction that is simultaneously a well-defined total order,
deterministic, and strictly non-disturbing within a kind. It is ~8 lines.

**Alternatives considered**: a global composite sort key (reorders same-kind ties — rejected);
declaring cross-kind ties impossible with floats and doing nothing (false — R-001 makes `adj = 1.0`
for all three kinds the *designed* outcome of the SC-002 scenario, so ties are now *likely* rather
than rare — rejected).

---

## R-005 — The evaluation set and runner (FR-023/FR-024/FR-025)

**Decision**: Two new files under `examples/`, no test framework, no CI, no config:

- **`examples/eval_questions.json`** — a JSON document (stdlib `json`, no new dependency) with a
  `corpus` list (the mixed corpus: one talk, its paper, its deck, plus unrelated items) and a
  `questions` list, each carrying the question text, the `kinds` label (which source kinds genuinely
  answer it — `[]` for the "nothing answers it" case), and an optional `scope` of item ids.
- **`examples/eval_citation_balance.py`** — a thin runner that, per question, prints the ordered
  citation list (rank, kind, item, locator, score) and the kinds it contains, then a recall /
  false-positive tally over the whole file.

**Retrieval entry point**: the runner calls `search.retrieve()`, **never** `search.ask()`.
`retrieve()` performs both branches, fusion, rebalancing, the cap and the trim — everything the
metric reads — and touches no answering model, which is what makes FR-023's "computable with no
answering model configured" true by construction rather than by configuration.

**The abstain case (FR-024)**: `retrieve()` returns `best_visual` and `best_text`, so the runner
reports `would_abstain = not (best_visual >= CONFIDENCE_THRESHOLD or best_text >=
TEXT_CONFIDENCE_THRESHOLD)` — the same two comparisons Gate 1 makes, read from the same config
values, with zero model calls. **Alternative considered**: calling `ask()` and reading
`abstained` — correct, but it fires the LLM on every *non*-abstaining question, costing money and
making the run non-reproducible. Rejected. The mirrored condition is recorded in the runner's
docstring as mirroring, not replacing, Gate 1 — which FR-017/D-004 leave untouched.

**Single-kind regression (FR-024, SC-003)**: obtained without building a second index, by reusing
the existing item-scoping (`video_ids=`, FR-022): a question with `"scope": ["<talk id>"]` sees a
corpus of exactly one kind. This also exercises FR-022 for free.

**SC-003's before/after diff**: the runner prints one deterministic line per citation, so the
evidence is `diff` of a run captured on `main` against a run on this branch — the same
capture-baseline-first discipline feature 002 used. No comparison logic goes into the runner.

**Corpus reproducibility (SC-006)**: an `--ingest` flag registers and ingests the `corpus` entries
in-process, exactly as `examples/quickstart.py` already does via `ingest_video`. Without the flag the
runner only reads an existing index — which is how SC-006 (benefit on a pre-change index, no
re-ingest) is demonstrated.

---

## R-006 — Answer-path wording (FR-010 … FR-014, SC-009)

**Finding**: an inventory of every user-visible or model-visible string in the answer path that
names videos as the thing searched:

| Site | Today | Required by |
|------|-------|-------------|
| [src/llm.py:36-65](../../src/llm.py#L36-L65) `SYSTEM` | "a question about a video", "video FRAME", "several from the same video", "different videos", "couldn't find it in the video" | FR-010, FR-011 |
| [src/llm.py:95-103](../../src/llm.py#L95-L103) `_intro` | "Each has a timestamp and a video frame" | FR-010 |
| [src/rag/search.py:22](../../src/rag/search.py#L22) `ABSTAIN` | "in your videos" | FR-012 |
| [src/rag/search.py:346](../../src/rag/search.py#L346) no-citations message | "Try ingesting a video first." | SC-009 |

**Decision**: Reword exactly these four sites to speak of *sources* — spoken content, printed pages
and slides — and extend `SYSTEM` rule 3 so that corroboration *across kinds* is explicitly a reason
to cite together in one paragraph (FR-011), while genuinely different points stay separate.

**Verified as needing no change** (recorded so implementation does not touch them):

- `_label()` at [src/llm.py:148-164](../../src/llm.py#L148-L164) already emits `page N of "…"`,
  `slide N of "…"`, or `@ MM:SS` per kind, and never a timestamp for a document — FR-013 already
  holds and the model cannot infer a wrong-kind anchor.
- `_where()` / `_fallback_answer()` at
  [src/rag/search.py:271-293](../../src/rag/search.py#L271-L293) already name each match by its own
  page/slide/timestamp and use kind-neutral prose ("Closest match", "Other relevant moments") —
  FR-014 already holds.
- `_validate_citations()` bounds `[n]` by the citation count regardless of kind — FR-015 already
  holds.

**Rationale**: The prose changes are confined to string literals; no control flow moves. Rule 3's
"same point → one paragraph" already exists — the edit widens its *examples* from "several from the
same video" to include cross-kind corroboration, which is the minimal change that produces SC-008.

**Alternative considered**: a per-kind system prompt selected from the slate's composition. Rejected
— more surface, provider-dependent, and the spec's Assumptions state the instructions are shared
across providers.

---

## R-007 — Where the rebalance sits in the read path

**Decision**: `retrieve()` keeps its exact shape; the pipeline becomes

```
_fuse(vhits, thits)         # unchanged scoring, now also records w["boosted"]
  → _rebalance(windows)     # NEW: adj per window, stable order, cross-kind tie-break
  → _cap_per_document(...)  # UNCHANGED (FR-009)
  → [:k]                    # UNCHANGED
```

`_fuse()` loses only its final `windows.sort(...)` line, which moves into `_rebalance()`; the scoring
loop above it is untouched apart from recording the boost flag it already computes.

**Rationale**: the cap must run *after* rebalancing, or it would evict a paper's pages based on the
pre-balance order and hand the freed slot to the wrong evidence. The trim stays last so the cap can
release slots to the next-best evidence of any kind (US3 acceptance 3). Gate 1 reads `best_visual` /
`best_text`, which are raw branch cosines computed before fusion — physically upstream of everything
here, so D-004/FR-017 hold by construction and require no code.

**Latency (SC-010)**: `_rebalance` is two passes over at most `2 × BRANCH_TOP_K = 40` windows of
dict arithmetic, issuing no retrieval, no I/O and no model call. Immeasurable against a Qdrant round
trip, let alone an LLM call.

---

## R-008 — Edge cases from the spec, resolved against the mechanism

| Spec edge case | Resolution | Why it needs no extra code |
|---|---|---|
| Text branch disabled | Every window is frame-only, every kind's observed coverage is 1 branch, no window is boosted → all ceilings equal → uniform scalar → order unchanged. Papers produce zero candidates and simply have no entry. | Falls out of observed coverage |
| More kinds than citation positions | The slate is filled in `adj` order and trimmed at `TOP_K`. Nothing reserves a slot, so nothing shrinks to make room. | FR-008 is the *absence* of a mechanism |
| A kind present but with no candidates | It contributes no windows, so it has no coverage entry and no ceiling. | Ditto |
| Ties after rebalancing | R-004 | — |
| One document matches everywhere | `_cap_per_document` still runs after rebalancing, still keyed on `locator is not None`. | Unchanged function |
| Image-only deck slide | Untouched: it fills the frame slot, keeps `modalities == {"frame"}`, and its thumbnail and slide locator are computed from the slide number. Its kind's coverage still counts the frame branch. | Feature 002 behavior |
| Scoped search | `video_ids` filters both branches *before* fusion, so coverage is observed only over the selection. | FR-022 falls out |
| Pre-change index | Nothing read by the mechanism is stored: `modalities`, ranks and scores are all computed per query from existing points. | FR-020/SC-006 hold by construction |

---

## Resolved unknowns summary

| # | Unknown | Resolution |
|---|---------|-----------|
| R-001 | How to make scores comparable across kinds | Per-kind ceiling normalization from observed branch coverage; internal `adj` only |
| R-002 | How to restate the agreement rule kind-neutrally without changing it | Extract the existing predicate into a named helper; reword the comment |
| R-003 | What `score` reports | Unchanged `rrf`; `adj` never leaves the ranker |
| R-004 | Deterministic cross-kind tie-break | Stable sort on `-adj`, then identity-keyed group ordering inside multi-kind tie runs |
| R-005 | Form of the evaluation set | `examples/eval_questions.json` + `examples/eval_citation_balance.py`, driven by `retrieve()` |
| R-006 | Which strings change | Four sites; three other sites verified as already compliant |
| R-007 | Where the rebalance sits | Between `_fuse` and `_cap_per_document`; gate untouched upstream |
| R-008 | Edge cases | All eight fall out of the mechanism; none needs dedicated code |

**No `NEEDS CLARIFICATION` markers remain.**
