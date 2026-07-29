# Contract: Read-Path Ranking

**Feature**: 003-cross-source-citation-balance | **Surface**: `src/rag/search.py` → `POST /api/ask`,
`GET /api/search`

This feature exposes no new interface. The two contracts that matter are (a) the `/api/ask` citation
payload, which must not move, and (b) the ranking guarantees callers may now rely on. Both are
stated as testable assertions.

---

## A. Citation payload — frozen

The response shape of `/api/ask` and `/api/search` is **byte-compatible with the pre-change
system**. No field is added, renamed, removed, retyped or given new meaning (D-002/FR-021).

```jsonc
{
  "n": 1, "kind": "video|paper|deck", "video_id": "…", "title": "…", "url": "…|null",
  "source": "youtube|upload|url", "page": 12, "slide": null, "ms": 84000,
  "timestamp": "01:24", "idx": 21, "thumbnail": "…|null", "media_url": "…|null",
  "deeplink": "…", "score": 0.0462, "transcript": "…|null", "modalities": ["frame","text"]
}
```

| Assertion | Requirement |
|---|---|
| A1 | `score` is the **unadjusted** fused score, exactly as today. The adjusted ranking score is internal and never serialized. | FR-021, R-003 |
| A2 | A citation's locator is kind-appropriate and derived from a retrieved hit — a video carries `ms`/`timestamp`, a paper carries `page`, a deck carries `slide` — never fabricated. | FR-018 |
| A3 | Consumers (the UI, `_fallback_answer`, the eval runner) need no change to read a citation. | D-002 |
| A4 | On a mixed-kind list, `score` may not decrease monotonically with `n`, because ordering uses the internal adjusted score. Recorded, not fixed. | R-003 |

---

## B. Ranking guarantees

Let `Q` be a question, `I` an unchanged index, `C(Q,I)` the returned citation list.

| # | Guarantee | Requirement |
|---|---|---|
| B1 | **Within-kind order is exactly preserved.** For any two windows of the same kind, their relative order in `C` after the change equals their relative order before it. | FR-003 |
| B2 | **Single-kind identity.** If every candidate in `I` (after scoping) is of one kind, `C(Q,I)` is identical — same citations, same order, same `score` values — to the pre-change system's. | FR-007, SC-003 |
| B3 | **Coverage neutrality.** A window reaching every branch its kind covers, at rank 0 on each, receives the same adjusted score as a window of any other kind doing the same. Score differences attributable purely to branch coverage are eliminated. | FR-001, US2-AC3 |
| B4 | **No reserved positions.** No kind is guaranteed a slot; a kind with no qualifying candidate contributes nothing and its would-be slot goes to the next-best evidence of any kind. | FR-006, FR-008 |
| B5 | **No bar lowering.** The eligible set is unchanged: rebalancing reorders the candidates the branches already returned and never admits evidence the pre-change system would have excluded. | D-003, FR-006 |
| B6 | **Determinism.** `C(Q,I)` is byte-identical across repeated runs, including when adjusted scores tie. Cross-kind ties break on `(video_id, locator-or-t)`; same-kind ties keep their existing order. | FR-004 |
| B7 | **Agreement set invariance.** The set of windows receiving the cross-modal multiplier is identical to the pre-change set. The rule is stated without naming a kind. | FR-002 |
| B8 | **Per-document cap intact.** ≤ `MAX_CITATIONS_PER_DOCUMENT` (3) citations per paper or deck; videos uncapped; the cap runs *after* rebalancing and cannot be bypassed by it. | FR-009 |
| B9 | **Gate 1 untouched.** Abstention still triggers on the raw per-branch bests, before any model call, with unchanged thresholds and unchanged trigger condition. The adjusted score is never compared against a threshold. | FR-017, D-004 |
| B10 | **Keyless.** Fusion, rebalancing, ordering and the fallback answer run with no LLM or embeddings API key. | FR-016, Principle III |
| B11 | **Tenant scoping unchanged.** Every candidate entering the ranker came from a `user_id`-filtered search; rebalancing introduces no cross-tenant read. | FR-019, Principle IV |
| B12 | **Index compatibility.** Every input to the mechanism (`modalities`, ranks, scores, `kind`, `locator`) is computed per query from existing points. No re-ingest, re-embed, backfill or migration. | FR-020, SC-006 |
| B13 | **Scoped search.** With `video_ids` set, coverage is observed only over the selection, so balance operates only across the kinds present in it. | FR-022 |

---

## C. Answer-synthesis contract (model-facing)

| # | Guarantee | Requirement |
|---|---|---|
| C1 | The model's instructions describe numbered moments drawn from the user's **sources** — spoken content, printed pages, slides — not from "a video". | FR-010, SC-009 |
| C2 | The instructions direct the model to cite evidence of different kinds that supports the **same** claim together on one claim, and to keep genuinely different points in separate claims. | FR-011, SC-008 |
| C3 | Each moment carries only its kind's anchor: `@ MM:SS` for a talk, `page N of "…"` for a paper, `slide N of "…"` for a deck. A document moment never shows a timestamp. | FR-013 |
| C4 | The abstain message names the user's **sources**, remains one honest sentence, and invents nothing. | FR-012 |
| C5 | With no model configured, the retrieval-only summary still renders, still names each match by its own locator, and uses kind-neutral wording. | FR-014, Principle III |
| C6 | Invented `[n]` references are still stripped from generated answers. | FR-015 |

C3, C5 and C6 hold **today** (`_label()`, `_where()`/`_fallback_answer()`, `_validate_citations()`);
they are contract items to be verified by inspection, not code to write (research R-006).
