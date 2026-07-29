# Phase 1 Data Model: Cross-Source Citation Balance

**Feature**: 003-cross-source-citation-balance | **Spec**: [spec.md](./spec.md) | **Research**: [research.md](./research.md)

This feature stores nothing. There is **no DDL, no migration, no Qdrant payload field, no new
collection, and no change to any persisted record** (D-001/FR-020). Every entity below is an
in-memory structure that lives for the duration of one `retrieve()` call, plus one committed data
file for the evaluation set.

---

## 1. Evidence window (in-memory, `src/rag/search.py`)

The dict built by `_fuse()`. **Existing fields are unchanged**; two internal fields are added.

| Field | Type | Status | Meaning |
|---|---|---|---|
| `video_id` | `str` | unchanged | Manifest id of the item (a talk, a paper, a deck) |
| `t` | `float` | unchanged | Seconds; the time key for a video window, `0.0` for a document |
| `kind` | `str \| None` | unchanged | `"video"` (or `None` on legacy points) / `"paper"` / `"deck"` |
| `locator` | `int \| None` | unchanged | Page for a paper, slide for a deck, `None` for a video |
| `modalities` | `set[str]` | unchanged | Which branches hit this window: `{"frame"}`, `{"text"}`, or both |
| `frame` | `dict \| None` | unchanged | Best hit from the image branch |
| `text` | `dict \| None` | unchanged | Best hit from the text branch |
| `rrf` | `float` | unchanged | Fused score: `frame.rrf + text.rrf`, ×`CROSS_MODAL_BOOST` when agreeing |
| **`boosted`** | `bool` | **NEW (internal)** | Whether this window earned the agreement multiplier |
| **`adj`** | `float` | **NEW (internal)** | Adjusted score: `rrf / ceiling(kind)`. Ordering only |

**Invariants**

- `adj` is **never** persisted, returned, or rendered. It exists between `_rebalance()` and the trim
  and is dropped when citations are built (FR-021, research R-003).
- `boosted` is `True` exactly when the existing predicate holds — `locator is None` **and** both
  modalities present. Recording it does not change it (FR-002).
- `rrf` is not mutated by rebalancing. The citation's `score` reads it, unchanged.

---

## 2. Kind coverage (in-memory, derived per query)

Computed by `_rebalance()` from the window list; not stored anywhere.

| Field | Type | Derivation |
|---|---|---|
| `kind` | `str \| None` | Group key — the window's `kind`, used opaquely, never compared to a literal |
| `branches` | `set[str]` | Union of `w["modalities"]` over that kind's windows in this result set |
| `boost` | `bool` | `any(w["boosted"])` over that kind's windows |
| `ceiling` | `float` | `len(branches) / RRF_K × (CROSS_MODAL_BOOST if boost else 1.0)` |

**Rules**

- `ceiling > 0` always: a kind only has an entry if it has ≥1 window, and a window always carries ≥1
  modality — so no division by zero is reachable (no guard is written for it; Principle I).
- A kind with **zero** windows has no entry, no ceiling, and no reserved position (FR-006, spec
  edge case "a kind is present in the corpus but returned no candidates").
- Coverage is **observed, not declared**. There is no per-kind table, so a fourth source kind is
  normalized correctly with no new code (D-006).
- Coverage is a function of the query's result set only, so the same question against an unchanged
  index yields the same ceilings (FR-004).

---

## 3. Adjusted score

```
adj(w) = w.rrf / ceiling(kind(w))
```

**Properties relied on by the requirements**

| Property | Consequence |
|---|---|
| The divisor is constant within a kind and strictly positive | Within-kind order preserved exactly (FR-003) |
| The divisor is independent of candidate quality | A weak candidate stays weak; no padding (D-003, FR-006) |
| Single kind ⇒ one divisor for every window | Order identical to today (FR-007, SC-003) |
| Same top rank on every branch a kind reaches ⇒ `adj = 1.0` | Talk, paper and deck of the same content tie (SC-002) |
| Pure arithmetic on values already in memory | No re-ingest, no extra retrieval (FR-020, SC-010) |

---

## 4. Ordering of the citation slate

Applied by `_rebalance()`, replacing the `windows.sort(key=rrf)` at the end of `_fuse()`:

1. **Stable sort on `-adj`.** Ties keep their incoming relative order — which, within a kind, is
   today's order (FR-003/FR-004).
2. **Cross-kind tie-break.** For each run of windows with an identical `adj` that contains more than
   one kind: order the kind-groups by `min((video_id, locator if locator is not None else t))` over
   each group's members; each group's internal order is untouched.

**Identity key**: `(video_id, locator)` for a document window, `(video_id, t)` for a video window —
i.e. item id, then locator or timestamp, as FR-004 specifies. Independent of branch return order.

Then, unchanged: `_cap_per_document()` (≤ `MAX_CITATIONS_PER_DOCUMENT` per paper/deck, videos
uncapped — FR-009), then `[:TOP_K]`.

---

## 5. Citation (returned payload) — **unchanged**

Every field of the three citation shapes (video / paper / deck) keeps its name, type and meaning
(D-002/FR-021). Restated here only to pin what implementation must not touch:

`n`, `kind`, `video_id`, `title`, `url`, `source`, `page`, `slide`, `ms`, `timestamp`, `idx`,
`thumbnail`, `media_url`, `deeplink`, `score`, `transcript`, `modalities`.

- `score` = `round(w["rrf"], 4)` — the **unadjusted** fused score (research R-003).
- Consequence, recorded: on a mixed-kind list, `score` no longer decreases monotonically down the
  list, because ordering uses `adj`. No UI change (Out of Scope).
- Locators remain kind-appropriate and derived from retrieved evidence (FR-018).

---

## 6. Evaluation question record (`examples/eval_questions.json`) — new committed data

```jsonc
{
  "corpus": [
    { "id": "…", "kind": "video|paper|deck", "url": "https://…", "title": "…" }
  ],
  "questions": [
    {
      "q": "…",                       // the question text
      "kinds": ["video", "paper"],    // labelled: kinds that genuinely answer it; [] = nothing does
      "scope": ["<item id>"],         // optional; restricts retrieval to these items (FR-022/FR-024)
      "note": "…"                     // optional; why this question is in the set
    }
  ]
}
```

| Field | Type | Rules |
|---|---|---|
| `corpus[].id` | `str` | Manifest id; used by `--ingest` and by `scope` |
| `corpus[].kind` | `str` | One of the manifest's `kind` values |
| `questions[].q` | `str` | Non-empty |
| `questions[].kinds` | `list[str]` | Subset of the kinds present in `corpus`; `[]` marks the abstain case |
| `questions[].scope` | `list[str] \| absent` | Item ids; absent = whole corpus |

**Coverage required by FR-024**: the file must contain at least one multi-kind question, one
single-kind-answer question on the mixed corpus, one `scope`d single-kind-corpus question, and one
`"kinds": []` question no source answers.

---

## 7. Evaluation metrics (computed, never stored)

Per question, from the returned citation list only — no answer prose, no model (FR-023):

| Metric | Definition |
|---|---|
| `kinds_returned` | `{c["kind"] for c in citations}` |
| `recall` | `\|kinds_returned ∩ labelled\| / \|labelled\|` (undefined, reported as `–`, when `labelled` is empty) |
| `false_positive` | `1` if `kinds_returned − labelled` is non-empty, else `0` |
| `multi_kind` | `1` if `\|kinds_returned\| > 1`, else `0` |
| `would_abstain` | `not (best_visual ≥ CONFIDENCE_THRESHOLD or best_text ≥ TEXT_CONFIDENCE_THRESHOLD)` |

Aggregates printed at the end: mean recall over labelled questions (SC-001), multi-kind rate over
multi-kind-labelled questions (SC-001), false-positive rate over single-kind-labelled questions
(SC-004), and abstain correctness over `"kinds": []` questions (SC-005).

---

## 8. What is explicitly NOT changed

| Surface | Status |
|---|---|
| `ms_videos` and every other Postgres table | Untouched — no DDL |
| `moments` / `moments_text` payloads, ids, `embed_version` | Untouched — no re-embed, no backfill |
| `src/config.py`, `.env.example` | Untouched — no new knob (D-005) |
| `MAX_CITATIONS_PER_DOCUMENT`, `_cap_per_document()` | Untouched (FR-009) |
| Gate 1, `CONFIDENCE_THRESHOLD`, `TEXT_CONFIDENCE_THRESHOLD` | Untouched (D-004/FR-017) |
| `_fuse()`'s window-keying and best-hit-per-modality logic | Untouched |
| `_label()`, `_where()`, `_fallback_answer()`, `_validate_citations()` | Untouched (research R-006) |
| `vector_store.py`, `db.py`, ingest, storage, UI | Untouched |
