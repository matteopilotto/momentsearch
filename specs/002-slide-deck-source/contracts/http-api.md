# Contract: HTTP API deltas

**Feature**: [../spec.md](../spec.md) | **Plan**: [../plan.md](../plan.md)

**No new routes, no new route family, no new module, no new status value** (D-011). Every endpoint
below already exists; this documents only what changes. Auth is unchanged: `Authorization: Bearer
<ADMIN_TOKEN>` on mutating calls, tenant from `X-User-Id` (default `default`).

Additive-only rule, as in feature 001: no existing request field becomes required, no existing
response field is removed or changes type for a video or a paper. A client that knows nothing about
decks keeps working (SC-009).

---

## `POST /api/videos/presign` — mint an upload URL

Unchanged in shape. The only delta is that `ALLOWED_UPLOAD_TYPES` widens (R-011) so a deck file
passes the gate:

| `content_type` | before | after |
|---|---|---|
| `video/*` | accepted | accepted |
| `application/pdf` | `415` | **accepted** |
| `application/vnd.openxmlformats-officedocument.presentationml.presentation` | `415` | **accepted** |
| anything else | `415` | `415` (message reworded to name videos **and** slide decks) |

The server still picks the key (`uploads/{user}/{up_<uuid>}{ext}`) and the client still never
supplies one (Principle IV). `MAX_UPLOAD_MB` applies unchanged. The endpoint does **not** learn
about `kind`: it is byte transport, and the worker validates the real content by magic number.

```json
{ "mode": "presigned", "video_id": "up_9f8e7d6c5b", "key": "uploads/alice/up_9f8e7d6c5b.pptx",
  "url": "https://…", "headers": { "Content-Type": "application/vnd.openxmlformats-officedocument.presentationml.presentation" } }
```

---

## `POST /api/videos` — register (202)

### Request — two accepted deck shapes

```jsonc
// A. by URL (PDF or PPTX)
{ "kind": "deck", "url": "https://example.org/talks/keynote.pptx", "title": "Keynote 2026" }

// B. by upload, after presign → PUT
{ "kind": "deck", "video_id": "up_9f8e7d6c5b", "key": "uploads/alice/up_9f8e7d6c5b.pptx",
  "title": "Keynote 2026" }
```

`kind` now accepts `"video"` (default) | `"paper"` | `"deck"`. `title` is optional in both shapes
(FR-008).

**Validation, in order:**

| Rule | Failure |
|---|---|
| bearer token valid | `401`, **and no manifest row is created** (US1-AS3) |
| `kind` ∈ {`video`, `paper`, `deck`} | `400` — unknown kind |
| deck: exactly one of `url` / (`video_id` + `key`) | `400` — provide either url or video_id+key |
| deck by URL: `url` matches `^https?://` | `400` — a deck requires an http(s) url |
| deck by upload: key starts with `uploads/{uid}/{video_id}` | `403` — key does not belong to this user/upload |
| deck by upload: object HEADs and is within `MAX_UPLOAD_MB` | `404` / `413` |

The file is **never** fetched, converted, rendered, or parsed in this request (FR-003/SC-001).
Registration is one INSERT, so acknowledgment latency is independent of deck size and slide count.
A dead URL registers fine and fails later in the worker with a reason.

**Row written** (see [../data-model.md](../data-model.md) §1):

| shape | `id` | `source` | `url` | `storage_key` |
|---|---|---|---|---|
| A (URL) | `dk_<10hex>` | `pdf_url` | the URL | `null` |
| B (upload) | the presigned `up_<10hex>` | `upload` | `null` | the verified key |

`source` reuses the **existing** arrival modes — no new value, none renamed (D-002/FR-004).

### Response `202`

```json
{ "video_id": "dk_a1b2c3d4e5", "status": "pending" }
```

Identical in shape to the video and paper paths. With `ENABLE_FAIR_DISPATCH=true` (default) no
`flow_run_id` is returned — the dispatcher, not the API, admits the row.

---

## `GET /api/videos` and `GET /api/videos/{id}` — list / status

No field changes: `_PUBLIC_FIELDS` already carries `kind` (added by feature 001). A deck simply
reports `"kind": "deck"` and reuses every existing field.

```jsonc
{
  "id": "dk_a1b2c3d4e5",
  "kind": "deck",
  "source": "pdf_url",
  "url": "https://example.org/talks/keynote.pptx",
  "title": "Keynote 2026",
  "status": "indexed",          // pending|queued|fetching|sampling|embedding|indexed|skipped|failed
  "error": null,                // reason string when status=failed (data-model §1.3)
  "frame_count": 42,            // SLIDES indexed (video-shaped column name — D-001)
  "progress": 1.0,
  "attempts": 1,
  "is_sample": false,
  "created_at": "…", "updated_at": "…"
}
```

**No new status value** (FR-007): the in-flight ceiling and every status consumer are untouched.

---

## `POST /api/videos/{id}/retry` (202) and `DELETE /api/videos/{id}`

Unchanged code, extended guarantee. Retry resets the row to `pending`; the dispatcher re-admits it.

Delete purges, for that tenant (FR-009):

| What | By | New for decks? |
|---|---|---|
| points in **both** Qdrant collections | `vector_store.delete_video()` | no — already clears both |
| every rendered slide image | `storage.delete_prefix(frame_prefix(uid, id))` | no — already called |
| the uploaded object (upload arrival only) | `storage.delete_key(row["storage_key"])` | no — already called |
| the manifest row | `db.delete_video()` | no |

Deleting a deck therefore requires **no code change** — the payoff of putting slide images under
the existing frame prefix (R-005/D-013).

---

## `POST /api/ask` — the read path

Request unchanged. Response gains one additive field on every citation.

```jsonc
{
  "question": "how does the attention block work?",
  "answer": "… [1] … [2] … [3]",
  "citations": [
    { "n": 1, "kind": "deck",  "video_id": "dk_a1b…", "title": "Keynote 2026",
      "slide": 12,                                   // NEW — deck locator (FR-034)
      "page": null, "ms": null, "timestamp": null,   // never a time (SC-005)
      "idx": 12,                                     // = slide; storage index of its image
      "thumbnail": "https://…/frames/alice/dk_a1b…/000012.jpg",   // ALWAYS present (FR-035)
      "media_url": null,                             // never a player (SC-005)
      "deeplink": "https://example.org/talks/keynote.pptx#page=12",
      "transcript": "Scaled dot-product attention …",// null when image-only (FR-033)
      "modalities": ["frame", "text"], "score": 0.0271, "url": "…", "source": "pdf_url" },

    { "n": 2, "kind": "paper", "slide": null, "page": 4,  "…": "unchanged from feature 001" },
    { "n": 3, "kind": "video", "slide": null, "page": null, "timestamp": "12:03", "…": "unchanged" }
  ]
}
```

**Guarantees this contract encodes:**

| | |
|---|---|
| `slide` is present (`null` for video/paper) on every citation | additive — SC-009 holds |
| a deck citation's `slide` always equals the retrieved point's `slide` | FR-017/SC-004 — never model-produced |
| `ms`, `timestamp`, `media_url` are `null` for a deck | SC-005 |
| `thumbnail` is non-null for a deck even when only the text branch hit | FR-035/SC-010 |
| `transcript` is `null` for an image-only deck hit, and nothing back-fills it | FR-033/D-015 |
| ≤ **3** citations carry the same deck `video_id` | FR-031/SC-006 |
| hits on different slides → different citations; same slide → one | FR-027/SC-003 |
| deck, paper, and video citations are ranked together in one list | FR-026/SC-006 |
| invented `[n]` in `answer` are stripped | FR-037 — `_validate_citations`, unchanged |

**Deeplink rules** (FR-034): URL-registered → `<url>#page=<slide>`; uploaded → the stored object
(presigned GET when the provider supports it, else `/api/video/{id}?u=<uid>`) with `#page=<slide>`
appended. Where the origin or viewer ignores the fragment, the link opens the deck and the slide
number in the citation text remains correct (spec Assumptions).

---

## What the LLM sees (internal contract, `llm._label`)

Deck evidence is labelled by slide and title, never by a time (FR-036/SC-005):

```text
[1] slide 12 of "Keynote 2026" transcript: "Scaled dot-product attention …"
[2] page 4 of "Attention Is All You Need" transcript: "…"          # paper, unchanged
[3] @ 12:03 transcript: "…"                                        # video, byte-identical
```

A caption-derived excerpt arrives already marked, because the mark lives in the indexed text
(R-008/FR-025/SC-008):

```text
[4] slide 7 of "Keynote 2026" transcript: "Slide image description (generated): a bar chart …"
```
