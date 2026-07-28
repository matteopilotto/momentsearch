# Contract: Qdrant payloads for deck points

**Feature**: [../spec.md](../spec.md) | **Data model**: [../data-model.md](../data-model.md)

Two existing collections, **no third one** (D-003/FR-016). A deck is the first source type that
writes to *both*.

| Collection | Vector | Existing producers | New producer |
|---|---|---|---|
| `moments` (`QDRANT_COLLECTION`) | CLIP, `CLIP_DIM` | video keyframes | **rendered slide images** |
| `moments_text` (`TEXT_COLLECTION`) | bge/OpenAI, `TEXT_EMBED_DIM` | transcript chunks, paper chunks | **slide text + captions** |

Indexed payload fields stay **`user_id`** (tenant index) and **`video_id`**. `kind` and `slide` are
never filtered on, so **no new payload index is created** (D-003/FR-017).

---

## 1. `moments` — deck slide image

```jsonc
{
  "user_id": "alice",          // tenant — every search/upsert/delete filters on it
  "video_id": "dk_a1b2c3d4e5", // the deck's item id
  "modality": "frame",
  "kind": "deck",              // absent on video keyframes — that is how they are told apart
  "slide": 12,                 // physical slide number, 1-based
  "idx": 12,                   // == slide: the storage index of frames/{user}/{item}/000012.jpg
  "embed_version": "clip-ViT-B-32-v1"
}
```

Point id: `point_id(video_id, slide)` = `uuid5(NAMESPACE_URL, "dk_a1b2c3d4e5:12")` — the existing
deterministic scheme, so a re-run overwrites (FR-018/SC-014).

**Absent by design**: `ms`, `t_start`, `t_end`. This is the **first time-less point** in the visual
collection, which is what FR-029 is about.

| Consumer | Behaviour with no time |
|---|---|
| `_fuse().ranked()` | `h.get("t_start", h.get("ms", 0)/1000)` → `0.0`; harmless, a deck window never keys on `t` |
| `_fuse()` bucketing | keys on `(video_id, slide)`, never on `Δt` (R-010) |
| citation builder | `ms`/`timestamp` set to `null` for a deck, never derived from `t` |
| UI | deck branch renders `slide N`, no player (R-015) |

**Video keyframe payloads are unchanged** — they keep carrying `ms`, `t_start`, `t_end`, `idx`, no
`kind`, and no `slide` (SC-009).

---

## 2. `moments_text` — deck slide passage

```jsonc
{
  "user_id": "alice",
  "video_id": "dk_a1b2c3d4e5",
  "modality": "text",
  "kind": "deck",              // "paper" for paper chunks; absent for transcript chunks
  "slide": 12,                 // 1-based; papers carry "page" here instead
  "text": "Scaled dot-product attention …",
  "embed_version": "BAAI/bge-small-en-v1.5-v1"
}
```

Point ids: `uuid5(NAMESPACE_URL, "{video_id}:text:{i}")` over the deck's whole chunk list — the
existing `upsert_chunks()` scheme (FR-018).

**Absent by design**: `t_start`, `t_end`, `ms`, `page`.

### 2.1 The three text-point flavours now coexisting

| flavour | `kind` | locator field | produced by |
|---|---|---|---|
| transcript chunk | *(absent)* | `t_start`/`t_end`/`ms` | `t_transcript` |
| paper chunk | `"paper"` | `page` | `t_ingest_paper` |
| **deck slide chunk** | `"deck"` | `slide` | `t_ingest_deck` |

Told apart by `kind`, exactly as feature 001 established. Nothing reads a locator field it did not
put there.

### 2.2 Captions

A caption is an ordinary deck text point with **no extra field** — its mark lives in `text`
(R-008/D-006/FR-025):

```jsonc
{ "…": "…", "kind": "deck", "slide": 7,
  "text": "Slide image description (generated): a bar chart comparing throughput across three model sizes …" }
```

This is what makes SC-008 hold everywhere for free: the citation card, the modal, the LLM prompt,
and `_fallback_answer` all render `text` verbatim, so none of them can present a machine
description as words printed on the slide.

Extracted text and caption are **separate points**, so a verbatim slide-text hit is never mixed
with machine prose. Both carry the same `(video_id, slide)` and therefore fuse into the same
citation.

---

## 3. The join — `(video_id, slide)`

The **only** link between a slide's image point and its text point(s). Identical in both payloads,
reconstructed at query time inside `_fuse()`.

Explicitly **not** introduced (D-003/FR-017): a shared point id, a cross-collection reference, a
foreign key, or a payload index on `kind` or `slide`.

**Discovered, never hydrated** (D-015/FR-033): the two slots of a window are filled only by hits
the branches actually returned. No post-fusion lookup back-fills a missing excerpt or a missing
image hit. A slide's *thumbnail* is not an exception — it is computed from `slide` arithmetically
(`frame_key(user, item, slide)`), not fetched from Qdrant.

---

## 4. Write and delete paths

| Operation | Call | Tenant safety |
|---|---|---|
| purge before re-index | `vector_store.delete_video(user_id, item_id)` | filter is `user_id` **and** `video_id`; clears **both** collections already |
| upsert slide images | `vector_store.upsert_frames(user_id, item_id, ids=slides, …)` | `user_id` in every payload |
| upsert slide text | `vector_store.upsert_chunks(user_id, item_id, …)` | `user_id` in every payload |
| search | `search()` / `search_text()` | `_user_filter(user_id, …)` on every call |
| delete an item | `vector_store.delete_video()` | as above |

No new vector-store function is required. `upsert_frames` takes an arbitrary `ids` iterable, so
passing slide numbers instead of frame indices needs no signature change (FR-043, Principle IV
preserved throughout).

---

## 5. Invariants preserved

- `embed_version` / `TEXT_EMBED_VERSION` stamped on every deck point (constitution).
- Deterministic `uuid5` ids in both collections → re-run overwrites, never duplicates.
- Payloads stay trimmed to filter/display fields; `title`, `url`, and `source` still join from
  Postgres at answer time.
- One shared collection per modality with a tenant payload index — never collection-per-user.
- Text-branch model and dim unchanged: deck chunks go through the same `embed_docs()` the
  transcript and paper branches use.
