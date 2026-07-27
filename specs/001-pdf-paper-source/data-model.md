# Phase 1 Data Model: PDF Research Papers as a Second Source Type

**Feature**: [spec.md](./spec.md) | **Plan**: [plan.md](./plan.md) | **Research**: [research.md](./research.md)

Three stores are involved and only two of them change. Object storage is listed because its
*non*-involvement is a requirement, not an omission.

---

## 1. `ms_videos` (Postgres) — the Source Item

The spec's **Source Item** entity. One table for both kinds (C-001).

### Change: one column

```sql
ALTER TABLE ms_videos ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'video';
```

Appended to the `SCHEMA` string in [src/db.py](../../src/db.py#L37) so `init_schema()` applies it
on every boot. `IF NOT EXISTS` + `DEFAULT 'video'` makes it idempotent and satisfies FR-003's
"items created before this feature MUST behave as `video` without operator action" — existing rows
are backfilled by the default in a single catalog update, with no data migration and no downtime.

No index is added on `kind`. Nothing filters by it: listing is per-tenant, scheduling is
kind-blind by design (R-008), and the citation join is by id.

### Column semantics for a paper row

| Column | Video today | Paper | Note |
|---|---|---|---|
| `id` | `yt_<11>` / `up_<10>` | `pp_<uuid4-hex-10>` | Server-minted (Principle IV) |
| `user_id` | tenant | tenant | Unchanged; from `X-User-Id` |
| **`kind`** | `'video'` | `'paper'` | **New.** What the item *is* |
| `source` | `youtube` \| `upload` | `pdf_url` | Arrival mode — orthogonal to `kind` (C-002) |
| `url` | YouTube URL | the registered PDF URL | The paper citation's link target (FR-016) |
| `storage_key` | upload key \| NULL | **always NULL** | FR-027: no bytes are persisted |
| `source_hash` | sha256 \| yt id | sha256 of the fetched bytes | Set in the fetch stage; drives `find_duplicate` |
| `title` | from yt-dlp / filename | operator's, else derived at parse | FR-001a; see R-007's overwrite hazard |
| `status` | lifecycle | **same values, no new ones** | FR-004a |
| `error` | failure reason | failure reason | FR-006 reasons enumerated below |
| `frame_count` | frames indexed | **chunks indexed** | Reused, not renamed — see below |
| `progress` | 0..1 in stage | 0..1 over pages parsed | Same meaning |
| `attempts` | retry counter | retry counter | Unchanged |
| `embed_version` | `EMBED_VERSION` (CLIP) | `TEXT_EMBED_VERSION` (bge) | Stamped per constitution |

**On reusing `frame_count` for a paper's chunk count**: this is C-001's "paper rows carry
video-shaped column names" cost, applied consistently rather than half-avoided. Adding a
`chunk_count` column would mean two nullable columns meaning the same thing, every reader
choosing between them, and the `_public()` projection growing a kind-conditional — new surface
area for a cosmetic gain, against Principle I. The API contract exposes it under its existing
name; [contracts/http-api.md](./contracts/http-api.md) states plainly that for a paper it counts
chunks.

### Lifecycle (FR-004 / FR-004a)

```
pending ──(dispatcher: wfq_claim)──> queued ──> fetching ──> embedding ──> indexed
                                                    │            │
                                                    ├────────────┴──> failed
                                                    └──> skipped   (duplicate source_hash)
```

Identical vocabulary to video, minus `sampling`, which a paper never enters. `INFLIGHT_STATUSES =
("queued", "fetching", "sampling", "embedding")` is **unchanged**, so both of a paper's in-progress
states already count against `DISPATCH_MAX_INFLIGHT` — FR-024 holds with no edit
([src/config.py](../../src/config.py#L113)).

### Failure reasons (FR-006 / SC-011)

Each must be distinguishable in `error`. Raised from the paper ingest task; the flow's existing
handler writes `f"{type(exc).__name__}: {exc}"`.

| Condition | Detected in | Reason text (shape) |
|---|---|---|
| non-2xx / unreachable | fetch | `unreachable source: HTTP 404` |
| not a PDF (HTML landing page, paywall) | fetch — content-type, then `%PDF-` magic bytes | `not a PDF: content-type text/html` |
| encrypted / permission-restricted | parse — `reader.is_encrypted` | `PDF is encrypted or permission-restricted` |
| zero pages / empty document | parse — `len(reader.pages) == 0` | `PDF has no pages` |
| over the ceiling | parse — page count, **before any extraction** | `PDF has 812 pages; the limit is 500` |
| no extractable text (scanned/image-only) | parse — all pages extract empty | `no extractable text (scanned or image-only PDF?)` |

FR-011/SC-011 invariant: every one of these ends the item in `failed` — never `indexed`, and never
`indexed` with zero chunks.

### Functions in `src/db.py`

| Function | Change |
|---|---|
| `upsert_pending` | Insert `kind` (INSERT column list + `VALUES`; the `ON CONFLICT` branch does not touch `kind` — an item never changes kind) |
| `set_status` | **None** — but see R-007: the *caller* must not pass a derived title over an operator's |
| `get_video`, `list_videos`, `videos_by_ids` | **None** — all `SELECT *`, so `kind` flows through automatically |
| `find_duplicate` | **None** — works for papers via `source_hash` |
| `delete_video` | **None** |
| `count_inflight`, `wfq_claim` | **None** — the C-001 payoff; Story 3 needs no implementation |

---

## 2. `moments_text` (Qdrant) — the Paper Passage

The spec's **Paper Passage** entity, sharing the collection with **Transcript Passage** (C-003).
Same 384-dim bge vectors, same distance, same collection config. **No schema change** — Qdrant
payloads are schemaless, so paper chunks simply carry two fields transcript chunks do not.

Full payload contract: [contracts/vector-payloads.md](./contracts/vector-payloads.md). Summary:

| Field | Transcript chunk (existing) | Paper chunk (new) |
|---|---|---|
| `user_id` | tenant | tenant — **mandatory**, tenant payload index (Principle IV) |
| `video_id` | video id | paper id (`pp_…`) |
| `modality` | `"text"` | `"text"` — same branch, no third branch (FR-009) |
| **`kind`** | *absent* | `"paper"` — the discriminator `_fuse()` reads |
| **`page`** | *absent* | 1-based physical page position (FR-008) |
| `t_start`/`t_end`/`ms` | seconds / ms | *absent* — a paper has no time (FR-016/FR-017) |
| `text` | the passage | the passage |
| `embed_version` | `TEXT_EMBED_VERSION` | `TEXT_EMBED_VERSION` |

**Existing transcript chunks are not backfilled with `kind: "video"`.** Absent `kind` reads as
falsy and takes the video path — so the millions of already-indexed points need no rewrite, and
FR-020/SC-009 is protected by doing nothing to them.

**Point ids** stay `uuid5(NAMESPACE_URL, f"{video_id}:text:{i}")` via the existing
`upsert_chunks()` — deterministic, so re-ingest overwrites (FR-010). A re-run that produces
*fewer* chunks would leave orphans at the tail, so the paper task calls
`vector_store.delete_video(user_id, paper_id)` before upserting, mirroring what `t_embed_index`
already does for frames. Note that helper clears *both* collections; for a paper the visual one is
a harmless no-op.

**Deletion** (FR-005): `delete_video(user_id, video_id)` is `user_id`-filtered and collection-wide,
so it purges a paper's chunks with no change (SC-010).

---

## 3. Object storage — deliberately unused

FR-027. A paper writes **nothing** durable: the worker streams the PDF to
`tempfile.gettempdir()/momentsearch/`, hashes it, extracts text, and unlinks it in the flow's
`finally`. Consequences that are requirements, not accidents:

- `storage_key` is always NULL, so `delete()`'s `if row.get("storage_key")` branch is skipped —
  delete works unchanged.
- No presign, so no client-supplied key exists to validate. The Principle IV "server picks the
  key" rule is satisfied vacuously, and the spec's forward note stands: should a future upload
  mode store bytes, the server chooses the location under the tenant's namespace.
- A citation's link is the origin URL and is only as durable as that origin (spec Assumptions,
  accepted for v1).

---

## 4. Citation — the read-path output shape

The spec's **Citation** entity, produced by `retrieve()` in
[src/rag/search.py](../../src/rag/search.py#L131). One list, two anchor types, ranked together
(FR-013). Wire contract: [contracts/http-api.md](./contracts/http-api.md).

| Field | Video citation | Paper citation |
|---|---|---|
| `n`, `video_id`, `title`, `url`, `score` | as today | as today (`url` = registered PDF URL) |
| **`kind`** | `"video"` | `"paper"` — **new field, present on both** |
| **`page`** | `null` | 1-based page (FR-008/SC-004) |
| `ms`, `timestamp`, `idx` | as today | **`null`** (FR-016: no playback timestamp) |
| `thumbnail`, `media_url` | as today | **`null`** (FR-016: no frame, no playback) |
| `deeplink` | `…?t=<secs>` | `<url>#page=<page>` — most PDF viewers honour the fragment |
| `source` | `youtube`/`upload` | `pdf_url` |
| `transcript` | transcript excerpt | the retrieved passage text |
| `modalities` | `["frame"]`/`["text"]`/both | always `["text"]` — a paper cannot earn the cross-modal boost (FR-021) |

Adding `kind` to *both* is intentional: the UI branches on `c.kind === "paper"` rather than
sniffing `c.page != null`, and video citations keep every field they have today, so SC-009 is a
pure superset — no field a current consumer reads changes value or disappears.

### Grouping rules (FR-014 / FR-015 / FR-015a)

1. **Bucket.** Paper hits group by `(video_id, page)`; video hits keep the existing
   `(video_id, ±FUSION_WINDOW_S)` window, and the two window sets never mix (R-004). Same page →
   one citation (US2-AS6). Different pages → different citations (US2-AS1/SC-003).
2. **Score.** Unchanged: `best_frame.rrf + best_text.rrf`, `× CROSS_MODAL_BOOST` only when both
   modalities are present. A paper window has no frame slot, so it is never boosted — FR-021, by
   construction rather than by a special case.
3. **Cap.** After the RRF sort, at most `MAX_CITATIONS_PER_PAPER = 3` windows survive per paper
   id; the rest are dropped and their slots fall to the next-ranked evidence of any kind
   (FR-015a/SC-005). Videos are never capped.
4. **Trim.** `[:TOP_K]` as today.

### Downstream consumers of the shape

| Consumer | Change |
|---|---|
| `_build_moments()` | Emits `page` alongside `timestamp`; still fetches a frame only when `idx is not None`, so a paper contributes text-only evidence |
| `llm._label()` | `[3] page 17 of "…"` for a paper; for a video `m["page"]` is `None`, so the existing `[3] @ 04:12` string is produced **byte-identically** (FR-017) |
| `_validate_citations()` | **Unchanged** — already bounds `[n]` by `len(citations)`, which is what FR-018/SC-004 need |
| `_fallback_answer()` | Must describe a page when the top citation is a paper; today it reads `top["timestamp"]`, which would render `None` for a paper-only library (Principle III) |
| `ui/index.html` | Card shows `p. 17`, no thumbnail placeholder; modal opens the source URL instead of a player (FR-016, US2-AS5) |
