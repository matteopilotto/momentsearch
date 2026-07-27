# Contract: `moments_text` payload for paper chunks

**Feature**: [../spec.md](../spec.md) | **Data model**: [../data-model.md](../data-model.md)

Paper chunks share the existing text collection with transcript chunks (C-003). This is the
payload contract both producers and both consumers must agree on. There is no third collection,
no third search call, and no third confidence threshold (FR-009).

---

## Collection

`TEXT_COLLECTION` (default `moments_text`), created by the existing
`vector_store.ensure_text_collection()`. Vector dim `TEXT_EMBED_DIM` (384 for the default bge
provider), cosine distance, `user_id` tenant payload index, `video_id` keyword index. **Unchanged
by this feature** — paper chunks are the same kind of vector from the same model.

Invariant carried over from the constitution: the text-branch model and dimension must match
between indexing and querying. Papers inherit this — they are embedded with `embed_docs()` and
queried with `embed_query()`, the same pair the transcript branch uses, so switching
`TEXT_EMBED_PROVIDER` re-seeds papers and transcripts together or neither.

---

## Point id

```python
uuid5(NAMESPACE_URL, f"{paper_id}:text:{i}")     # i = chunk ordinal, 0-based
```

Produced by the existing `vector_store.upsert_chunks()` with no change. Deterministic, so
re-ingesting a paper overwrites its chunks instead of duplicating them (FR-010), and it cannot
collide with a frame id (`uuid5` of `"{video_id}:{frame_idx}"`, a different string, in a different
collection).

**Stale-tail rule**: because ids are ordinal, a re-run producing *fewer* chunks would strand the
surplus. The paper ingest task therefore calls `vector_store.delete_video(user_id, paper_id)`
before upserting — the same guard `t_embed_index` already applies to frames.

---

## Payload

```jsonc
{
  "user_id": "alice",                 // MANDATORY — tenant filter + payload index (Principle IV)
  "video_id": "pp_a1b2c3d4e5",        // the paper's manifest id
  "modality": "text",                 // same retrieval branch as transcripts (FR-009)
  "kind": "paper",                    // discriminator read by _fuse() and citation building
  "page": 4,                          // 1-based PHYSICAL page position (FR-008)
  "text": "…the passage…",            // shown in the citation, fed to the LLM as evidence
  "embed_version": "BAAI/bge-small-en-v1.5-v1"   // TEXT_EMBED_VERSION, stamped per constitution
}
```

### Field rules

| Field | Rule |
|---|---|
| `user_id` | Always present. Every search, upsert, and delete is filtered on it. A tenant can never receive another tenant's paper chunk (FR-026). |
| `video_id` | The `pp_…` id. Makes `delete_video` and `video_ids` scoping work with no new code. |
| `modality` | Always `"text"`. Papers add no third branch. |
| `kind` | Always `"paper"` on a paper chunk. **Absent** on transcript chunks — see compatibility below. |
| `page` | Integer ≥ 1, physical position counting from 1, **not** the printed folio (spec Assumptions). Never null on a paper chunk. |
| `text` | The chunk as embedded. Kept in the payload because citations display it and the LLM is given it as evidence. |
| `embed_version` | `TEXT_EMBED_VERSION`, so a model upgrade can re-embed papers in the background like everything else. |

### Fields deliberately absent

`t_start`, `t_end`, `ms` — a paper has no time. Their absence is what makes FR-016 (no `00:00` on
a paper citation) and FR-017 (the model never sees a paper as occurring at a timestamp) structural
rather than a formatting rule someone can forget.

---

## Backward compatibility with existing transcript chunks

Transcript chunks written before this feature carry **no `kind` field**. Consumers must treat
absent `kind` as the video path — `hit.get("kind") == "paper"` is the only test, never
`hit["kind"] == "video"`.

Consequences, all intentional:

- **No backfill.** Not one existing point is rewritten, which is the cheapest possible protection
  for FR-020/SC-009.
- **New transcript chunks are not stamped with `kind: "video"` either.** Adding it would be churn
  in the video path for no behavioural gain (Principle II), and it would create a window where
  some transcript chunks have the field and some do not — which readers must tolerate anyway.

---

## Consumer contract (`src/rag/search.py`)

A hit returned by `vector_store.search_text()` is a paper hit iff `hit.get("kind") == "paper"`.
For such a hit:

1. it buckets by `(video_id, page)` — never by `FUSION_WINDOW_S` (FR-014);
2. it fills only the `text` slot of its window, so `CROSS_MODAL_BOOST` can never apply (FR-021);
3. its window contributes a citation carrying `page`, and `null` for `ms`/`timestamp`/`idx`/
   `thumbnail`/`media_url` (FR-016);
4. its `score` participates in `best_text` exactly like a transcript hit — which is what makes a
   paper-only library clear Gate 1 instead of abstaining (FR-019/FR-022/SC-006), with no change to
   `TEXT_CONFIDENCE_THRESHOLD`.
