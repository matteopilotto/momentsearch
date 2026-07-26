# Contract: HTTP API deltas

**Feature**: [../spec.md](../spec.md) | **Plan**: [../plan.md](../plan.md)

**No new routes, no new route family, no new module** (C-005). Every endpoint below already
exists; this documents only what changes. Auth is unchanged throughout: `Authorization: Bearer
<ADMIN_TOKEN>` on mutating calls, tenant from `X-User-Id` (default `default`).

Additive-only rule: no existing request field becomes required, and no existing response field is
removed or changes type for a video. A client that knows nothing about papers continues to work.

---

## `POST /api/videos` — register (202)

### Request

```jsonc
{
  "kind": "paper",                 // NEW. "video" (default) | "paper"
  "url":  "https://arxiv.org/pdf/1706.03762",   // required when kind=paper
  "title": "Attention Is All You Need"          // OPTIONAL (FR-001a)
}
```

`kind` defaults to `"video"`, so today's two request shapes (`{url}` for YouTube,
`{video_id, key}` for an upload) are untouched.

**Validation, in order:**

| Rule | Failure |
|---|---|
| `kind` ∈ {`video`, `paper`} | `400` — unknown kind |
| paper: `url` present and `http(s)://` | `400` — a paper requires an http(s) url |
| paper: `video_id`/`key` **must not** be supplied | `400` — no client-supplied storage key exists for a paper (FR-027) |
| bearer token valid | `401`, **and no manifest row is created** (US1-AS2) |

The URL is **not** fetched, HEAD-ed, or content-sniffed here (FR-002/SC-001). Registration is one
INSERT; a dead URL registers fine and fails later in the worker with a reason, which is what makes
acknowledgment latency independent of document size.

### Response `202`

```json
{ "video_id": "pp_a1b2c3d4e5", "status": "pending" }
```

Identical in shape to the video path. With `ENABLE_FAIR_DISPATCH=true` (default) no
`flow_run_id` is returned, because the dispatcher — not the API — admits the row.

---

## `GET /api/videos` and `GET /api/videos/{id}` — list / status

`_PUBLIC_FIELDS` gains **`kind`**. Nothing else changes.

```jsonc
{
  "id": "pp_a1b2c3d4e5",
  "kind": "paper",                 // NEW on every item, "video" for everything else
  "source": "pdf_url",             // arrival mode (C-002)
  "url": "https://arxiv.org/pdf/1706.03762",
  "title": "Attention Is All You Need",
  "status": "indexed",             // same vocabulary as videos (FR-004a)
  "error": null,
  "frame_count": 47,               // for a paper: CHUNKS indexed (see data-model.md §1)
  "progress": 1.0,
  "attempts": 1,
  "is_sample": false,
  "created_at": "…", "updated_at": "…"
}
```

Papers appear in the same listing as videos, newest first, and are told apart by `kind`
(US1-AS4). No new status value appears in `status` for any item, ever (FR-004a).

---

## `POST /api/videos/{id}/retry` and `DELETE /api/videos/{id}`

**No contract change and no code change.** Both work on a paper as they do on a video (FR-005):

- retry sets `pending` and the dispatcher re-admits it fairly;
- delete purges the chunks via the `user_id`-filtered `delete_video`, skips the storage-key branch
  (always NULL for a paper), and removes the row (SC-010).

---

## `POST /api/ask` — the read path

**Request: unchanged.** No source-type switch, no routing parameter, no "search papers" mode
(FR-013). `video_ids` scoping works on papers for free — a paper id is just an id.

### Response: `citations[]` gains two fields

```jsonc
{
  "question": "How is multi-head attention motivated?",
  "answer": "…grounded prose with [1] [3] references…",
  "citations": [
    {
      "n": 1,
      "kind": "paper",                       // NEW — present on every citation
      "video_id": "pp_a1b2c3d4e5",
      "title": "Attention Is All You Need",
      "url": "https://arxiv.org/pdf/1706.03762",
      "source": "pdf_url",
      "page": 4,                             // NEW — 1-based physical page (FR-008)
      "ms": null, "timestamp": null, "idx": null,   // FR-016: no playback anchor
      "thumbnail": null, "media_url": null,         // FR-016: no frame, no playback
      "deeplink": "https://arxiv.org/pdf/1706.03762#page=4",
      "score": 0.0161,
      "transcript": "…the retrieved passage text…",
      "modalities": ["text"]                 // a paper is always text-only (FR-021)
    },
    {
      "n": 2,
      "kind": "video",                       // NEW field; every other field unchanged
      "video_id": "yt_7xTGNNLPyMI",
      "page": null,                          // NEW field, null for videos
      "ms": 252000, "timestamp": "04:12", "idx": 63,
      "thumbnail": "https://…", "media_url": null,
      "deeplink": "https://youtu.be/7xTGNNLPyMI?t=252",
      "score": 0.0242, "transcript": "…", "modalities": ["frame", "text"]
    }
  ],
  "llm_used": true, "llm_source": "server", "llm_model": "gpt-4o-mini"
}
```

### Guarantees this response must satisfy

| # | Guarantee | Source |
|---|---|---|
| A | One list mixes both kinds, ranked together; no separate paper section | FR-013 / US2-AS4 |
| B | `page` equals the page of the passage actually retrieved, for 100% of paper citations | FR-008 / SC-004 |
| C | Two passages from the same page → **one** citation | FR-014 / US2-AS6 |
| D | Passages from different pages → **different** citations, up to 3 per paper | FR-014/015/015a / SC-003 |
| E | A paper citation carries **no** `timestamp`, `thumbnail`, or `media_url` | FR-016 / US2-AS5 |
| F | `[n]` references in `answer` that are not in `citations` are stripped | FR-018 (existing `_validate_citations`) |
| G | Papers-only library → grounded answer, not `abstained: true` | FR-019/022 / SC-006 |
| H | Papers-free library → **identical citations in identical order** to before this feature | FR-020 / SC-009 |

Guarantee H is the sharpest constraint on the implementation and the reason `_fuse()` keeps its
video predicate literally unchanged (see [../research.md](../research.md) R-004).

---

## `GET /api/config`

**Unchanged.** No paper-related field is added: nothing in the UI needs to know whether papers
exist before rendering a citation, since every citation now states its own `kind`.
