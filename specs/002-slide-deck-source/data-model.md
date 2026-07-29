# Phase 1 Data Model: Slide Decks as a Third Source Type

**Feature**: `002-slide-deck-source` | **Spec**: [spec.md](./spec.md) | **Research**: [research.md](./research.md)

Three stores are involved and **none gains a table, collection, or index**: Postgres `ms_videos`
gains a third `kind` value, Qdrant `moments` and `moments_text` gain a payload shape each, and
object storage gains slide JPEGs under the existing frame prefix.

---

## 1. Source Item — `ms_videos` (Postgres)

**No DDL change.** The `kind` column already exists (`ALTER TABLE … ADD COLUMN IF NOT EXISTS kind
TEXT NOT NULL DEFAULT 'video'`, added by feature 001). Decks are the third value it can hold.

| Column | Deck value | Note |
|---|---|---|
| `id` | `dk_<10hex>` (URL) / `up_<10hex>` (upload) | R-012; the prefix reflects arrival, `kind` identifies the deck |
| `user_id` | tenant from `X-User-Id` | Principle IV |
| `kind` | **`'deck'`** | the only new value in the system |
| `source` | `'pdf_url'` (URL) / `'upload'` (upload) | **no new arrival-mode value** (D-002/FR-004) |
| `url` | the `http(s)` deck URL, else `NULL` | |
| `storage_key` | `uploads/{user}/{id}.{ext}`, else `NULL` | server-chosen, re-verified at register |
| `source_hash` | SHA-256 of the **original** bytes | pre-conversion (R-013) |
| `title` | operator-supplied, else worker-derived | never overwritten once set (FR-008) |
| `status` | existing vocabulary only | see §1.1 |
| `error` | failure reason string | see §1.3 |
| `frame_count` | **number of slides indexed** | accepted D-001 cost: a video-shaped column name |
| `progress` | 0..1 within the current stage | |
| `attempts`, `embed_version`, timestamps | as today | `embed_version` = `TEXT_EMBED_VERSION` |

**Column-name debt** (accepted by D-001, same as 001): `ms_videos` holds decks, `frame_count`
holds a slide count, `video_id` names an item id in every payload and citation. Renaming is
explicitly out of scope.

### 1.1 Lifecycle — reused verbatim (FR-006, FR-007, D-011)

```text
pending ─► queued ─► fetching ─► sampling ─► embedding ─► indexed
                         │           │            │
                         └───────────┴────────────┴──► failed
                         └──► skipped   (duplicate source_hash for this tenant)
```

| Status | What a deck is doing |
|---|---|
| `fetching` | acquiring bytes (URL fetch or bucket download), hashing, dup check, **PPTX → PDF conversion** |
| `sampling` | rendering slides to JPEG and uploading them under the item's frame prefix |
| `embedding` | CLIP-embedding slide images + bge-embedding slide text/captions, upserting both collections |

`VIDEO_STATUSES` and `INFLIGHT_STATUSES` in `src/config.py` are **unchanged** — which is precisely
why the ceiling and every status consumer need no change (FR-041).

### 1.2 Validation rules

| Rule | Where enforced | Source |
|---|---|---|
| `kind ∈ {video, paper, deck}` | `register()` | FR-001 |
| deck requires `url` **xor** (`video_id` + `key`) | `register()` | FR-002 |
| `url` matches `^https?://` | `register()` | FR-002 |
| upload key starts with `uploads/{uid}/{video_id}` and the object HEADs | `register()` | FR-002, Principle IV |
| bytes are PDF (`%PDF-`) or PPTX (`PK\x03\x04`) | worker, at fetch | FR-010 |
| document not encrypted | worker, `parse_pages()` | FR-010 |
| slide count ≥ 1 | worker, `parse_pages()` | FR-010 |
| slide count ≤ **500** | worker, `parse_pages()`, **before any indexing** | FR-011, D-012 |
| ≥ 1 slide rendered, else fail | worker, render stage | FR-012, Edge Cases |
| zero extractable text is **not** an error | worker (check omitted for decks) | FR-021, D-010 |

### 1.3 Failure reasons (FR-010) — each distinguishable, all human-readable

| Cause | Reason string |
|---|---|
| unreachable | `unreachable source: HTTP 404` / `unreachable source: <reason>` |
| wrong type | `not a slide deck: content-type text/html` / `not a slide deck (expected PDF or PPTX)` |
| encrypted | `PDF is encrypted or permission-restricted` |
| conversion missing | `PPTX conversion unavailable: LibreOffice is not installed` |
| conversion failed | `PPTX conversion failed: <detail>` / `PPTX conversion timed out` |
| zero slides | `PDF has no pages` |
| over limit | `PDF has 700 pages; the limit is 500` |
| nothing renderable | `no slide could be rendered` |

The encrypted / zero / over-limit strings come from the reused `paper.parse_pages()` (R-003) and
are shared, not duplicated.

---

## 2. Deck Slide Passage — `moments_text` (Qdrant)

Lives beside transcript chunks and paper chunks in the **existing** text collection (D-003). Point
id: `uuid5(NAMESPACE_URL, "{item_id}:text:{i}")` — the existing `upsert_chunks()` scheme, so a
re-run overwrites (FR-018).

| Field | Type | Value |
|---|---|---|
| `user_id` | str | tenant — **filtered on every search/upsert/delete** |
| `video_id` | str | the deck's item id |
| `modality` | str | `"text"` |
| `kind` | str | **`"deck"`** |
| `slide` | int | physical slide number, **1-based** |
| `text` | str | the slide's extracted text, **or** a caption (see below) |
| `embed_version` | str | `TEXT_EMBED_VERSION` |

Absent by design: `t_start`, `t_end`, `ms`, `page`. A deck has no time and no page.

**Two producers of this point kind:**

1. **Extracted slide text** — from `chunk_pages()` (R-004). Usually one point per slide; a dense
   slide may yield several, all with the same `slide`.
2. **Caption** — one point, only for sparse slides, only when a model is configured, `text`
   beginning with `"Slide image description (generated): "` (R-008/D-006). Marked in the text
   itself so the mark survives into the citation, the modal, the LLM prompt, and
   `_fallback_answer` with no per-site plumbing.

Both are ordinary text points: nothing downstream needs to know which producer made one.

---

## 3. Deck Slide Image — `moments` (Qdrant)

Lives beside video keyframes in the **existing** visual collection (D-003). Point id:
`point_id(item_id, slide)` = `uuid5(NAMESPACE_URL, "{item_id}:{slide}")` — the existing
deterministic scheme with the slide number in the index position (R-005).

| Field | Type | Value |
|---|---|---|
| `user_id` | str | tenant |
| `video_id` | str | the deck's item id |
| `modality` | str | `"frame"` |
| `kind` | str | **`"deck"`** |
| `slide` | int | physical slide number, 1-based |
| `idx` | int | **equal to `slide`** — the storage index of its rendered JPEG |
| `embed_version` | str | `EMBED_VERSION` (CLIP) |

Absent by design: `ms`, `t_start`, `t_end`. **This is the first time-less point in the visual
collection** — FR-029 exists because of it. `_fuse()`'s `ranked()` already tolerates it
(`h.get("t_start", h.get("ms", 0)/1000)` → `0.0`), and a deck window never keys on time anyway.

`idx` is carried so the existing `_thumb_url(user, item, idx)` path works untouched; it is
redundant with `slide` by construction, which is what makes a thumbnail derivable from the slide
number alone (D-013).

### 3.1 The join between a slide's two points

`(video_id, slide)`, carried identically in both payloads, reconstructed at query time in `_fuse()`.
No shared point id, no cross-collection reference, no foreign key, **no new payload index** —
neither `kind` nor `slide` is ever filtered on (D-003/FR-017). The only indexed payload fields
remain `user_id` (tenant index) and `video_id`.

---

## 4. Slide image object

| | |
|---|---|
| Key | `frames/{user_id}/{item_id}/{slide:06d}.jpg` — `storage.frame_key(user, item, slide)` |
| Format | JPEG q80, long edge 1024 px (R-006) |
| Written | worker, `sampling` stage, after `delete_prefix()` clears a prior run (FR-018) |
| Read | citation thumbnails via presigned GET, and `_build_moments()` for the LLM |
| Purged | `delete_prefix(frame_prefix(user, item))` in `DELETE /api/videos/{id}` — **already there** (FR-009) |

Durable, unlike a paper's bytes (D-013). Tenant-scoped at the path level (Principle IV).

---

## 5. Citation *(extended)*

One shape, three anchors. Fields are the existing ones; a deck fills a different subset.

| Field | video | paper | **deck** |
|---|---|---|---|
| `kind` | `"video"` | `"paper"` | **`"deck"`** |
| `page` | `null` | page no. | `null` |
| `slide` | `null` | `null` | **slide no.** ← new field |
| `ms` / `timestamp` | ms / `MM:SS` | `null` | **`null` / `null`** (SC-005) |
| `idx` | frame index | `null` | **slide no.** |
| `thumbnail` | frame URL | `null` | **slide image URL — always present** (FR-035) |
| `media_url` | upload playback URL | `null` | **`null`** (SC-005) |
| `deeplink` | `…?t=<s>` | `<url>#page=<n>` | **`<url or object>#page=<slide>`** |
| `transcript` | excerpt / `null` | excerpt | excerpt **or `null`** when image-only (FR-033) |
| `modalities` | `["frame"]`/`["text"]`/both | `["text"]` | `["frame"]` / `["text"]` / both |
| `title`, `url`, `source`, `score`, `n`, `video_id` | joined from Postgres at answer time | | |

`slide` is a new key on every citation (`null` for videos and papers) — additive, so existing
consumers are unaffected (SC-009).

### 5.1 Fusion window (internal, `_fuse()`)

```text
window = { video_id, kind, locator, t, rrf, modalities, frame, text }
```

`locator` = `page` for a paper, `slide` for a deck, `None` for a video. It is the whole
generalization: bucketing, the cross-modal boost guard, and the per-document citation cap all key
off `locator is None` (R-010, FR-027/FR-028/FR-031/FR-032).

### 5.2 Deck scoring (D-009/FR-032)

```text
score = best_frame_rrf + best_text_rrf        # no multiplier, ever, for a deck
```

A slide's image and its text are one artifact observed twice, not independent corroboration.

---

## 6. State transitions — deck ingest

```text
register        → pending                       (API, ≤1s, no I/O on the file — FR-003)
dispatcher      → queued                        (existing WFQ, unchanged — FR-040)
acquire+hash    → fetching
  duplicate?    → skipped   "duplicate of <id>"
  PPTX?         → convert to PDF (same stage)   fail → failed (conversion reason)
parse+guards    → (encrypted | 0 slides | >500) → failed, nothing indexed  (FR-011)
render+upload   → sampling                      0 rendered → failed
caption         → best-effort, never fatal      (D-005/FR-023)
embed+upsert    → embedding                     both collections
done            → indexed, frame_count = slides (never with 0 points — FR-012)
```

Purge-before-write at both stages makes a re-run idempotent (FR-018/SC-014):
`storage.delete_prefix(frame_prefix)` before uploading images, `vector_store.delete_video()` — which
already clears **both** collections — before upserting points.

---

## 7. What is deliberately NOT added

- No new table, no new column, no new index (Postgres).
- No third collection, no new payload index (Qdrant).
- No new status value, no new arrival-mode value.
- No new env knob: 500 slides, ≤3 citations/deck, 1024 px, 120 chars, 20 captions are all module
  constants (Principle I, FR-011/FR-024/D-012).
- No new key prefix, serving route, or signing scheme.
