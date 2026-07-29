# MomentSearch — Architecture Overview

Audience: a senior engineer new to the repo. Every claim below is anchored to a file and, where
useful, a line number. Where I could not determine something from the code, it is called out
explicitly in [Unverified / could not determine](#unverified--could-not-determine).

This document was written by reading the source, not the prose docs. Where `README.md` /
`CLAUDE.md` disagree with the code, the code wins and the divergence is recorded in
[Observations](#observations).

---

## 1. System overview

**What it does.** MomentSearch is a multimodal video RAG service. A user supplies a video (browser
upload or a YouTube URL); a background pipeline samples keyframes, drops perceptual near-duplicates,
CLIP-embeds the survivors, and indexes them into Qdrant. YouTube videos additionally get their
caption track chunked and embedded into a second, text-only Qdrant collection. At query time both
branches run, fuse by reciprocal rank, and a vision LLM writes a citation-bearing answer over the
top frames + transcript excerpts — or the system abstains without calling the LLM at all.

**Consumers.**
- A single-page browser UI, served by the API itself from [ui/index.html](ui/index.html)
  (no build step; Tailwind + Google Fonts pulled from CDNs at [ui/index.html:7-10](ui/index.html#L7-L10)).
  Two modes injected server-side: `/` = curated read-only sample corpus, `/get-started` = bring your
  own videos ([src/api/search.py:215-234](src/api/search.py#L215-L234)).
- A JSON HTTP API (`/api/*`) usable directly — the README documents curl flows.
- A library/CLI path: [examples/quickstart.py](examples/quickstart.py) imports `src.*` directly and
  runs the ingest flow in-process with no services beyond Postgres + Qdrant.

**Runtime topology — one Docker image, four entrypoints.** The image
([Dockerfile](Dockerfile)) bakes `src/` + `ui/` and CPU-only torch; the command selects the role:

| Process | Command | Role |
|---|---|---|
| `api` | `uvicorn src.app:app` (default `CMD`) | HTTP API + UI. Stateless; schedules work, never does it. |
| `worker` | `python -m src.worker` | Serves the Prefect flow **and** hosts the WFQ dispatcher thread. |
| `clip` | `uvicorn src.clip_service:app --port 8001` | One warm CLIP (+ bge) model behind a URL. |
| `seed` | `python -m src.seed` | One-shot startup gate; indexes the 4 sample talks, then exits. |

Deployment targets: `docker compose` locally ([docker-compose.yml](docker-compose.yml)) and Fly.io
with three process groups ([fly.toml:26-31](fly.toml#L26-L31)). All durable state is rented:
Neon Postgres, Qdrant Cloud, an object store (S3/GCS/Tigris), Prefect Cloud as the queue. The only
exception is `STORAGE_PROVIDER=local`, a dev-only mode that writes under `./data`
([src/config.py:17](src/config.py#L17), [src/storage.py](src/storage.py)).

```mermaid
graph TB
    subgraph Browser
        UI["ui/index.html<br/>single page, no build"]
    end

    subgraph "api process (stateless)"
        APP["src/app.py<br/>FastAPI, 2 routers"]
        VID["src/api/videos.py<br/>presign · register · lifecycle"]
        SRCH["src/api/search.py<br/>/api/ask · /api/llm · UI · dev media"]
        RAG["src/rag/search.py<br/>retrieve → fuse → gate → answer"]
    end

    subgraph "worker process"
        DISP["src/dispatcher.py<br/>WFQ thread"]
        FLOW["src/ingest/pipeline.py<br/>Prefect flow: fetch→sample→embed→transcript"]
    end

    CLIP["clip process<br/>src/clip_service.py<br/>warm CLIP + bge"]
    SEED["seed process<br/>src/seed.py (one-shot gate)"]

    PG[("Neon Postgres<br/>ms_videos · ms_user_llms")]
    QD[("Qdrant<br/>moments · moments_text")]
    OBJ[("Object storage<br/>uploads/ · frames/")]
    PF{{"Prefect Cloud<br/>queue + run history"}}
    LLM{{"Vision LLM<br/>OpenAI-compatible / NVIDIA / Anthropic"}}
    YT{{"YouTube via yt-dlp"}}

    UI -->|"POST /api/videos/presign"| VID
    UI -->|"PUT file (presigned)"| OBJ
    UI -->|"POST /api/videos"| VID
    UI -->|"POST /api/ask"| SRCH
    UI -->|"GET presigned thumbs"| OBJ

    APP --- VID
    APP --- SRCH
    SRCH --> RAG

    VID -->|"src/jobs.py::run_deployment<br/>(FIFO mode only)"| PF
    VID --> PG
    VID --> OBJ
    VID -->|"delete_video"| QD

    DISP -->|"wfq_claim + enqueue"| PF
    DISP --> PG
    PF -.->|"long-poll, flow.serve()"| FLOW
    FLOW --> PG
    FLOW --> OBJ
    FLOW --> QD
    FLOW --> YT
    FLOW -->|"/embed/images · /embed/docs"| CLIP

    RAG -->|"/embed/text · /embed/query"| CLIP
    RAG --> QD
    RAG --> PG
    RAG --> OBJ
    RAG --> LLM

    SEED --> FLOW
```

---

## 2. Architecture

### 2.1 Layering and module boundaries

```
src/config.py      — every env knob, module-level constants (the one config seam)
src/db.py          — Postgres access layer (raw SQL, psycopg3 pool)
src/storage.py     — object storage façade, 5 providers behind one interface
src/jobs.py        — Prefect trigger (26 lines; the API's only coupling to the queue)
src/llm.py         — provider-switched vision LLM calls
src/samples.py     — the curated 4-video corpus + `is_sample` guard

src/api/*          — HTTP surface only (validation, auth, tenant resolution)
src/rag/*          — read path: embeddings, vector store, retrieve/fuse/gate/answer
src/ingest/*       — write path: fetch, frames, dedup, transcript, Prefect flow
```

The boundary that carries the most weight: **the API never imports `src/ingest/`**. `src/api/videos.py`
imports `jobs`, which imports only `prefect.deployments.run_deployment`
([src/jobs.py:13](src/jobs.py#L13)). That is what keeps torch, ffmpeg and yt-dlp out of the API
process. The second: `src/rag/embeddings.py` imports torch *inside functions*
([src/rag/embeddings.py:38-43](src/rag/embeddings.py#L38-L43)) so remote-CLIP processes never load it.

Dependency direction is acyclic and shallow: `api/ → rag/ → {config, db, storage, llm}` and
`ingest/ → {config, db, storage, rag/vector_store, rag/embeddings}`. Nothing in `rag/` or `ingest/`
imports `api/`.

### 2.2 Control flow 1 — write path (async, `202` immediately)

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser
    participant A as api (videos.py)
    participant S as Object storage
    participant P as Postgres
    participant D as dispatcher (worker thread)
    participant F as Prefect Cloud
    participant W as worker (pipeline flow)
    participant Q as Qdrant

    B->>A: POST /api/videos/presign {filename, content_type, size}
    A->>A: size / content-type checks, server mints key uploads/{uid}/{vid}.{ext}
    A-->>B: {url, headers}
    B->>S: PUT bytes (bypasses the API entirely)
    B->>A: POST /api/videos {video_id, key}
    A->>A: re-verify key prefix belongs to (uid, video_id)
    A->>S: HEAD key (exists? under MAX_UPLOAD_MB?)
    A->>P: upsert_pending(status='pending')
    A-->>B: 202 {status: "pending"}

    loop every DISPATCH_INTERVAL_S (3s)
        D->>P: count_inflight() → free slots
        D->>P: wfq_claim(slots) — round-robin ACROSS users, pending→queued
        D->>F: run_deployment("ms-ingest-video/ingest")
    end

    F-->>W: scheduled run (long-poll, outbound only)
    W->>P: status=fetching
    W->>S: download upload  (or yt-dlp for YouTube)
    W->>P: source_hash; find_duplicate → 'skipped' short-circuit
    W->>P: status=sampling
    W->>W: ffmpeg → MJPEG in memory → dHash dedup
    W->>S: PUT thumbnails frames/{uid}/{vid}/NNNNNN.jpg (8-way pool)
    W->>P: status=embedding
    W->>Q: delete_video(uid, vid) then upsert CLIP vectors (CLIP_BATCH=128)
    W->>P: status=indexed, frame_count, embed_version
    W->>Q: transcript chunks → moments_text (best-effort, YouTube only)
```

Key details:

- **The dispatcher lives in the worker, not the API** ([src/worker.py:30-31](src/worker.py#L30-L31)).
  In the default `ENABLE_FAIR_DISPATCH=true` mode the API's `register` does *not* touch Prefect at
  all — it returns `pending` and lets the dispatcher admit it
  ([src/api/videos.py:146-149](src/api/videos.py#L146-L149)).
- **Fairness is implemented in SQL**, not in Prefect: `wfq_claim`
  ([src/db.py:190-225](src/db.py#L190-L225)) ranks each user's pending rows by age with
  `row_number() OVER (PARTITION BY user_id ...)` and orders by that rank first, so a round takes
  everyone's oldest before anyone's second. The claim itself is
  `UPDATE ... WHERE status='pending' RETURNING`, which is what makes concurrent dispatchers safe.
- **Idempotency**: Qdrant point IDs are `uuid5("{video_id}:{frame_idx}")`
  ([src/rag/vector_store.py:76-77](src/rag/vector_store.py#L76-L77)) and transcript points
  `uuid5("{video_id}:text:{i}")` ([src/rag/vector_store.py:182](src/rag/vector_store.py#L182)), so a
  re-run overwrites rather than duplicates. `t_sample` also clears the frame prefix before uploading
  ([src/ingest/pipeline.py:78](src/ingest/pipeline.py#L78)).
- **Ordering constraint**: `t_transcript` must run *after* `t_embed_index`, because the latter's
  `delete_video` purges **both** collections ([src/rag/vector_store.py:212-219](src/rag/vector_store.py#L212-L219),
  [src/ingest/pipeline.py:168-169](src/ingest/pipeline.py#L168-L169)). Reordering the two silently
  drops all transcript vectors.
- **Retry policy is per task**, so a completed stage isn't redone: `fetch` retries 2×
  ([src/ingest/pipeline.py:38](src/ingest/pipeline.py#L38)), `embed-index` 2×
  ([:95](src/ingest/pipeline.py#L95)), `transcript` 1× ([:123](src/ingest/pipeline.py#L123)).
  `t_sample` has **no** retries ([:67](src/ingest/pipeline.py#L67)).

### 2.3 Control flow 2 — read path (`POST /api/ask`)

Implemented end-to-end in [src/rag/search.py](src/rag/search.py):

1. **Two branches, no router.** Visual: CLIP text-embed → `moments`
   ([:115](src/rag/search.py#L115)). Text: bge/OpenAI query-embed → `moments_text`
   ([:123](src/rag/search.py#L123)). Both always run — there is deliberately no query classifier.
   (They run *sequentially* on one thread; see [Observations](#observations).)
2. **Fusion** `_fuse()` ([:31-74](src/rag/search.py#L31-L74)): each branch is ranked independently and
   scored `1/(RRF_K + rank)` because CLIP cosines (~0.3) and bge cosines (~0.7) are not comparable.
   Hits within `FUSION_WINDOW_S` (15s) in the same video collapse into one "moment window"; only the
   **best hit per modality** is kept per window (the comment at
   [:61-65](src/rag/search.py#L61-L65) records the bug this fixed: a burst of near-identical frames
   out-summing a genuine cross-modal match); windows with both modalities get ×`CROSS_MODAL_BOOST`.
3. **Rebalance** `_rebalance()`: each window's fused score is divided by the ceiling its source kind
   could attain given the branches it reached in *this* result set (observed, not a per-kind table),
   so a paper or a deck isn't structurally outranked by a video purely for scoring on more branches.
   Runs between `_fuse()` and the per-document cap; the cap and the `TOP_K` trim are unchanged and
   still run after it.
4. **Gate 1 — free abstention** ([:225-229](src/rag/search.py#L225-L229)): if neither branch's *raw*
   best cosine clears its own threshold (`CONFIDENCE_THRESHOLD=0.2` visual,
   `TEXT_CONFIDENCE_THRESHOLD=0.35` text), return `ABSTAIN` with **no LLM call**. The gate
   deliberately uses raw cosines, never the RRF (or rebalanced) score, which is tiny by construction.
5. **Answer**: `_build_moments` pulls the frame JPEGs from object storage 6-way in parallel
   ([:193-194](src/rag/search.py#L193-L194)); `llm.answer` downscales each to `LLM_IMAGE_MAX_PX`
   before it becomes image tokens ([src/llm.py:106-116](src/llm.py#L106-L116)).
6. **Citation validation**: `_validate_citations` strips any `[n]` the model invented
   ([:170-179](src/rag/search.py#L170-L179)).
7. **No-LLM fallback**: `_fallback_answer` ranks the closest moments and says plainly that it is
   similarity, not synthesis ([:158-167](src/rag/search.py#L158-L167)). This is what keeps retrieval
   keyless.

Model selection is per tenant: `resolve_llm` prefers the user's own `ms_user_llms` row, falling back
to the server's `LLM_*` env config ([:199-208](src/rag/search.py#L199-L208)).

### 2.4 Design patterns actually in use

- **Façade over swappable providers.** `storage.py` (5 providers, one interface),
  `llm.py` (3 providers, lazily imported SDKs), `embeddings.py` (local vs. remote CLIP, fastembed vs.
  OpenAI text) all use the same shape: a public function that branches on a config constant.
- **"Inference is a URL."** `CLIP_SERVICE_URL` set → HTTP to the warm model; unset → in-process
  ([src/rag/embeddings.py:155-196](src/rag/embeddings.py#L155-L196)). Nothing else changes when you
  move the model to a GPU box.
- **Outbox/claim queue in SQL** in front of a hosted queue (the WFQ dispatcher) — fairness is a
  property the hosted queue doesn't offer, so it's kept in the DB.
- **Startup gate as a deployment primitive** — the same one-shot process is `depends_on:
  service_completed_successfully` in compose ([docker-compose.yml:54-55](docker-compose.yml#L54-L55))
  and `release_command` on Fly ([fly.toml:24](fly.toml#L24)). A failing seed aborts the deploy.
- **Process-local resource pools guarded by PID.** `db.pool()` recreates the pool when
  `os.getpid()` changes ([src/db.py:21-34](src/db.py#L21-L34)) because Prefect forks flow
  subprocesses and a child reusing the parent's SSL sockets corrupts the TLS stream.
- **Confidence funnel** — cheap checks before expensive ones (retrieval ms → gate → LLM seconds).

---

## 3. Data models

Schema lives in one string constant, `db.SCHEMA` ([src/db.py:37-70](src/db.py#L37-L70)), applied by
`init_schema()` via `CREATE TABLE IF NOT EXISTS` at API boot
([src/app.py:31](src/app.py#L31)), worker boot ([src/worker.py:25](src/worker.py#L25)) and seed
([src/seeding.py:57](src/seeding.py#L57)). **There is no migration tool and no version table** — see
[Observations](#observations).

```mermaid
erDiagram
    ms_videos {
        TEXT id PK "yt_<11char> | up_<uuid10> — NOT user-scoped"
        TEXT user_id "tenant, from X-User-Id"
        TEXT source "youtube | upload"
        TEXT url "YouTube URL"
        TEXT storage_key "uploads/<user>/<id>.<ext>"
        TEXT source_hash "sha256(file) | youtube id"
        TEXT title
        TEXT status "pending→queued→fetching→sampling→embedding→indexed|skipped|failed"
        TEXT error
        INT frame_count
        REAL progress "0..1 within current stage"
        INT attempts
        TEXT embed_version
        TIMESTAMPTZ created_at
        TIMESTAMPTZ updated_at
    }
    ms_user_llms {
        TEXT user_id PK
        TEXT provider "openai | nvidia | anthropic"
        TEXT model
        TEXT base_url
        TEXT api_key "PLAINTEXT"
        TIMESTAMPTZ updated_at
    }
    qdrant_moments {
        UUID id PK "uuid5(video_id:frame_idx)"
        VECTOR vec "CLIP, 512d for ViT-B/32, cosine"
        TEXT user_id "tenant payload index"
        TEXT video_id
        INT ms
        INT idx
        FLOAT t_start
        FLOAT t_end
        TEXT modality "frame"
        TEXT embed_version
    }
    qdrant_moments_text {
        UUID id PK "uuid5(video_id:text:i)"
        VECTOR vec "bge 384d | OpenAI 1536d, cosine"
        TEXT user_id
        TEXT video_id
        INT ms
        FLOAT t_start
        FLOAT t_end
        TEXT text "the transcript chunk itself"
        TEXT modality "text"
        TEXT embed_version
    }
    object_storage {
        KEY uploads "uploads/{user_id}/{video_id}.{ext}"
        KEY frames "frames/{user_id}/{video_id}/{idx:06d}.jpg"
    }

    ms_videos ||--o{ qdrant_moments : "video_id (soft FK, cross-store)"
    ms_videos ||--o{ qdrant_moments_text : "video_id (soft FK, cross-store)"
    ms_videos ||--o| object_storage : "storage_key + frame prefix"
```

**Relationships are soft and cross-store.** There is no FK between Postgres and Qdrant; consistency
is maintained procedurally — `DELETE /api/videos/{id}` fans out to Qdrant, the frame prefix, the raw
object, then the row, in that order ([src/api/videos.py:202-206](src/api/videos.py#L202-L206)).

**Denormalization / caching:**
- Qdrant payloads are deliberately *trimmed* to filter/display fields. Titles and URLs are **not**
  denormalized into vectors — they are joined from Postgres at answer time via
  `db.videos_by_ids` ([src/db.py:164-170](src/db.py#L164-L170), used at
  [src/rag/search.py:129](src/rag/search.py#L129)). One extra query per ask, one source of truth.
- `moments_text` payloads *do* store the chunk text itself — that's the excerpt the LLM reads
  ([src/ingest/pipeline.py:148](src/ingest/pipeline.py#L148)).
- `embed_version` / `TEXT_EMBED_VERSION` stamped on every point so a model upgrade can re-embed
  selectively in the background.
- Frame thumbnails in object storage are a materialized cache of the video — regenerable, and
  regenerated wholesale on re-ingest.
- No Redis/memcache layer anywhere. In-process caching is limited to `@lru_cache` on model handles
  ([src/rag/embeddings.py:38,46,86,116](src/rag/embeddings.py#L38)) and module-level singletons for
  the Qdrant/S3 clients.

**Qdrant storage profile** (defaults ON, because frames explode vector counts):
originals on disk, int8-quantized copies pinned in RAM, HNSW graph on disk, queries rescore against
the originals ([src/rag/vector_store.py:91-127](src/rag/vector_store.py#L91-L127),
[:159-164](src/rag/vector_store.py#L159-L164)). One shared multi-tenant collection with
`is_tenant=True` on `user_id`, never collection-per-user, with a graceful fallback for older Qdrant
servers that lack `is_tenant` ([:111-121](src/rag/vector_store.py#L111-L121)).

---

## 4. API contracts

Contracts are **defined and enforced in the same place** — FastAPI route signatures + Pydantic
models in `src/api/`. There is no OpenAPI spec file, no schema package, no client SDK; the
generated `/docs` from FastAPI is the only machine-readable contract. Versioning: the app declares
`version="1.0.0"` ([src/app.py:44](src/app.py#L44)) but **no route is version-prefixed** — there is
no versioning strategy in the code.

### HTTP surface

| Method & path | Auth | Body / params | Notes |
|---|---|---|---|
| `POST /api/videos/presign` | Bearer | `PresignRequest{filename, content_type, size}` | Server mints the key. Returns `mode: presigned\|direct`. [videos.py:66](src/api/videos.py#L66) |
| `PUT /api/videos/{id}/content?key=` | Bearer | raw stream | **Dev only** — 400s when the provider can presign. [videos.py:86](src/api/videos.py#L86) |
| `POST /api/videos` | Bearer | `RegisterRequest{url \| video_id+key, title}` | `202`. YouTube URL must match the 11-char id regex. [videos.py:117](src/api/videos.py#L117) |
| `GET /api/videos?status=` | **none** | — | Lists the tenant's manifest. [videos.py:166](src/api/videos.py#L166) |
| `GET /api/videos/{id}` | **none** | — | 404s on tenant mismatch. [videos.py:171](src/api/videos.py#L171) |
| `POST /api/videos/{id}/retry` | Bearer | — | Resets to `pending`. [videos.py:179](src/api/videos.py#L179) |
| `DELETE /api/videos/{id}` | Bearer | — | Purges vectors + frames + object + row. 403 on sample ids. [videos.py:191](src/api/videos.py#L191) |
| `POST /api/ask` | **none** | `AskRequest{question, video_id?, video_ids?, top_k?}` | The whole read path. [search.py:139](src/api/search.py#L139) |
| `GET /api/config` | **none** | — | LLM status, upload mode, limits. [search.py:42](src/api/search.py#L42) |
| `GET /api/llm` | **none** | — | Masked settings (`…last4` hint). [search.py:92](src/api/search.py#L92) |
| `PUT /api/llm` | Bearer | `LLMSettings{provider, model, base_url?, api_key?}` | Empty `api_key` keeps the stored one. [search.py:101](src/api/search.py#L101) |
| `POST /api/llm/test` | Bearer | — | Sends one 32×32 image — proves vision capability, not just connectivity. [search.py:110](src/api/search.py#L110) |
| `DELETE /api/llm` | Bearer | — | [search.py:124](src/api/search.py#L124) |
| `GET /api/frame/{vid}/{name}?u=` | **none** | — | **Dev only**; 404s when presigning is available. [search.py:153](src/api/search.py#L153) |
| `GET /api/video/{vid}?u=` | **none** | — | **Dev only**; implements HTTP Range/206. [search.py:166](src/api/search.py#L166) |
| `GET /api/health` | none | — | `{"ok": true}` |
| `GET /` · `GET /get-started` | none | — | The two UI modes. |

**Auth model — two orthogonal, weak mechanisms:**

1. **`require_auth`** ([src/api/videos.py:44-48](src/api/videos.py#L44-L48)) — a single global
   `ADMIN_TOKEN` bearer, compared with `!=` (not constant-time). **When `ADMIN_TOKEN` is empty the
   check is a no-op** — everything is open. Applied only to mutating routes.
2. **Tenancy** — the `X-User-Id` header, validated against `^[A-Za-z0-9_-]{1,64}$` and defaulting to
   `"default"` ([src/api/videos.py:51-55](src/api/videos.py#L51-L55)). It is **self-asserted**: there
   is no signature, session, or JWT. `config.py:42-45` states plainly that this is a placeholder for
   real auth, and that the data model is already user-tagged so swapping it in is local.

Consequence worth internalizing: the token authorizes *writing*, the header selects *whose data* —
so one valid token can act as any tenant, and read endpoints need no token at all.

### Internal service contract (CLIP service)

Plain JSON over HTTP, no auth, defined in [src/clip_service.py](src/clip_service.py) and consumed by
`_post` in [src/rag/embeddings.py:135-150](src/rag/embeddings.py#L135-L150) (which retries 12× at 5s
intervals to cover a cold model load):

```
GET  /healthz       -> {ok, model, dim}
POST /embed/images  {jpegs_b64: [str]} -> {vectors: [[float]]}
POST /embed/text    {text: str}        -> {vector: [float]}      # CLIP space
POST /embed/docs    {texts: [str]}     -> {vectors: [[float]]}   # bge space
POST /embed/query   {text: str}        -> {vector: [float]}      # bge query prompt
```

Note the asymmetry: `/embed/text` (CLIP) and `/embed/query` (bge) are different vector spaces on the
same service. On Fly this listens on `::` because private networking is IPv6-only
([fly.toml:29-31](fly.toml#L29-L31)).

### Event/job contract

One Prefect deployment, `"ms-ingest-video/ingest"` ([src/jobs.py:15](src/jobs.py#L15)), parameters
`{video_id, user_id}`, registered by the worker's `flow.serve()`
([src/worker.py:39](src/worker.py#L39)) and triggered fire-and-forget (`timeout=0`).

### Library exports

No `__all__`, no packaging metadata (`setup.py`/`pyproject.toml` are absent) — `src` is imported by
path. `examples/quickstart.py:38` does `sys.path.insert` to make it importable. The de-facto public
functions for embedding are `rag_search.ask()`, `ingest_video()`, and `db.upsert_pending()`.

---

## 5. Dependencies

From [requirements.txt](requirements.txt) — deliberately short, and every entry is load-bearing:

| Package | Why it's load-bearing |
|---|---|
| `fastapi` / `uvicorn[standard]` | Both HTTP services; Pydantic validation *is* the API contract. |
| `python-dotenv` | `load_dotenv()` at [config.py:14](src/config.py#L14) — the single config entrypoint. |
| `psycopg[binary,pool]>=3.1` | Postgres + the `ConnectionPool` with `check_connection` that survives Neon dropping idle SSL connections ([db.py:29-32](src/db.py#L29-L32)). |
| `prefect>=3.0` | The entire orchestration layer: queue, retries, run history, worker long-poll. Deep coupling — `@flow`/`@task` decorators, `flow.serve()`, `run_deployment`. |
| `boto3` | S3 protocol for `aws`, `gcp` (interop endpoint) and `flyio` (Tigris) — one client, three endpoints. Presigning requires `s3v4` ([storage.py:69](src/storage.py#L69)). |
| `google-cloud-storage` | Only for `STORAGE_PROVIDER=gcp_native`. **Functionally duplicates boto3** for the `gcp` provider — the trade is HMAC keys vs. service-account JSON. Imported lazily, so it costs nothing at runtime. |
| `qdrant-client>=1.12` | Vector store. `>=1.12` matters: `KeywordIndexParams(is_tenant=True)` is a newer API, with a fallback path for older servers. |
| `sentence-transformers` (+ torch) | CLIP for the visual branch. The heaviest dependency by far — torch is installed CPU-only in a separate pip step ([Dockerfile:21](Dockerfile#L21)) because the default Linux wheel pulls ~6GB of unused CUDA. |
| `pillow` | JPEG decode for CLIP, the dHash in `dedup.py`, and LLM-bound downscaling. |
| `numpy` | Vector math, `packbits` for the perceptual hash. |
| `fastembed` | bge for the transcript branch — ONNX, **no torch**, no API key. This is what keeps the text branch free and keyless. |
| `yt-dlp>=2026.7.4` | YouTube acquisition *and* caption extraction (transcript.py reuses `_yt_opts`). Structurally fragile — see below. |
| `openai>=1.30` | Answer synthesis for `openai`/`nvidia` providers **and** the optional OpenAI text-embedding path. |
| `anthropic` | Commented out at [requirements.txt:31](requirements.txt#L31); `LLM_PROVIDER=anthropic` fails with `ImportError` at call time unless installed manually. Deliberate, but it means a config value can select a code path with no installed dependency. |

**Risk flags (facts):**
- `yt-dlp` is the most volatile dependency in the tree and the pin is a floor (`>=2026.7.4`), so a
  fresh `pip install` behaves differently from an old image. It also requires a **Node runtime plus a
  remotely-fetched EJS solver component** at runtime ([config.py:240-248](src/config.py#L240-L248),
  [fetch.py:89-92](src/ingest/fetch.py#L89-L92)) — i.e. the worker downloads executable extractor
  components from GitHub at ingest time.
- **Every dependency is an unpinned floor (`>=`)**; there is no lockfile. Two builds a month apart
  are not the same software. The Docker image is the only reproducibility mechanism.
- `torch` is not in `requirements.txt` at all — it's installed only by the Dockerfile's CPU-only
  step. A bare `pip install -r requirements.txt` gets it transitively from
  `sentence-transformers`, i.e. the full CUDA wheel.
- Frontend CDN dependencies (`cdn.tailwindcss.com`, Google Fonts) mean the UI degrades badly offline
  and pulls third-party JS at runtime.
- Nothing here is unmaintained or pinned to an old major.

---

## 6. Cross-cutting concerns

**Configuration.** One module, `src/config.py`, read at import time into module-level constants, with
typed helpers `_envbool/_int/_float` that swallow parse errors and fall back to defaults
([:20-35](src/config.py#L20-L35)). The convention "no `os.getenv` outside config" holds with exactly
one exception: `WORKER_CONCURRENCY` at [src/worker.py:32](src/worker.py#L32). Every knob is mirrored
in `.env.example` — I diffed the env keys in `.env.example` against the names read in `config.py` and
found no drift beyond `PREFECT_API_URL`/`PREFECT_API_KEY`, which the Prefect SDK reads directly.

Because constants are bound at import, config is effectively immutable — with one deliberate
exception: `seeding.py` **mutates the module attributes** `config.MAX_FRAMES` and
`config.FRAME_INTERVAL_SEC` at [src/seeding.py:63-64](src/seeding.py#L63-L64) to make the demo corpus
index in ~2 minutes. This only works because `frames.py` reads `config.X` at call time rather than
importing the names ([src/ingest/frames.py:18](src/ingest/frames.py#L18) says so explicitly). It is a
genuine coupling: changing `frames.py` to `from ..config import MAX_FRAMES` would silently break
seeding.

**Secrets.** Env vars throughout; `.env` locally, `fly secrets` in production. Two non-obvious bits:
`gcs_service_account_info()` rebuilds service-account JSON from exploded `GOOGLE_CLOUD_*` vars and
defensively strips quotes because `fly secrets import` keeps them literally while dotenv strips them
([config.py:69-90](src/config.py#L69-L90)). And **tenant LLM API keys are stored in plaintext** in
`ms_user_llms.api_key` — never returned in full (`_masked` exposes only the last 4,
[search.py:83-89](src/api/search.py#L83-L89)), but at rest they are unencrypted.

**Error handling.** Three distinct strategies, applied consistently:
- *Fail the job, record why*: the flow's `except` writes `status='failed'` with
  `"{type}: {message}"` into the row and re-raises so Prefect marks the run Failed
  ([pipeline.py:172-174](src/ingest/pipeline.py#L172-L174)).
- *Degrade rather than fail*: Qdrant unreachable at boot only prints a warning
  ([app.py:39-40](src/app.py#L39-L40)); a missing collection is translated into "no results" by
  string-matching the exception text ([vector_store.py:166-171](src/rag/vector_store.py#L166-L171) —
  brittle, but bounded); the transcript task swallows everything and returns 0
  ([pipeline.py:152-154](src/ingest/pipeline.py#L152-L154)); a frame that can't be fetched becomes
  `None` and the moment goes to the LLM transcript-only
  ([search.py:186-190](src/rag/search.py#L186-L190)).
- *Never die*: the dispatcher thread catches everything per tick
  ([dispatcher.py:55-56](src/dispatcher.py#L55-L56)) and the worker retries `serve()` forever on
  15s backoff ([worker.py:36-45](src/worker.py#L36-L45)), with Fly's `restart policy = 'always'` as
  defense in depth ([fly.toml:43-46](fly.toml#L43-L46)).
- *Recover state*: if `run_deployment` fails, the dispatcher puts the row back to `pending`
  ([dispatcher.py:41-42](src/dispatcher.py#L41-L42)).

**Logging & observability.** `print()` only, with consistent `[stage]` prefixes
(`[worker]`, `[dispatch]`, `[seed]`, `[fetch]`, `[transcript]`, `[sample]`, `[ingest]`). No logging
module, no structured logs, no metrics, no tracing, no error reporting. The flow sets
`log_prints=True` ([pipeline.py:157](src/ingest/pipeline.py#L157)) so worker prints land in the
Prefect Cloud UI — **Prefect Cloud is the de-facto observability plane** for ingest (run history,
retries, logs), and the `ms_videos.status`/`progress`/`error` columns are the user-facing view. The
read path has no telemetry at all: no latency, cost, abstention-rate, or gate-trip metrics.

**Authentication/authorization.** Covered in §4. Additional authorization logic that is *not* auth:
sample videos are undeletable ([videos.py:196-198](src/api/videos.py#L196-L198)); the upload key
prefix is re-verified server-side on both the direct-upload and register paths
([videos.py:92, 129](src/api/videos.py#L129)); every Qdrant read/write/delete goes through
`_user_filter` ([vector_store.py:80-88](src/rag/vector_store.py#L80-L88)).

**Concurrency model.** Four different models coexist, which is worth knowing before you debug a
stall:
- *API*: every route is `def`, not `async def` (except `upload_direct`), so FastAPI runs them in
  AnyIO's threadpool — bounded at 40 threads by default. `/api/ask` blocks a thread for the whole
  multi-second LLM call. The Postgres pool is `max_size=5` ([db.py:30](src/db.py#L30)), so ~5
  concurrent DB-touching requests is the real ceiling.
- *Worker*: `flow.serve(limit=WORKER_CONCURRENCY)` runs flows in **subprocesses** — the reason
  `db.pool()` is PID-guarded. Scale horizontally with replicas.
- *Within a flow*: `ThreadPoolExecutor` for the I/O-bound fan-outs — 8 concurrent thumbnail PUTs
  ([pipeline.py:35](src/ingest/pipeline.py#L35)), 6 concurrent frame GETs at answer time
  ([search.py:193](src/rag/search.py#L193)).
- *Model access*: a module-level `threading.Lock` serializes all inference because
  sentence-transformers models are not thread-safe ([embeddings.py:33, 65](src/rag/embeddings.py#L65))
  — so the CLIP service is effectively **single-threaded for inference** regardless of uvicorn
  workers.
- *Dispatcher*: one daemon thread per worker process; correctness under multiple workers relies on
  the atomic SQL claim.

---

## 7. Testing & CI

**There is no test suite.** No `tests/`, no `pytest`, no test dependency, no fixtures — this is
stated as intentional in [CLAUDE.md](CLAUDE.md) and [CONTRIBUTING.md:53](CONTRIBUTING.md#L53), where
the entire verification bar is *"the app still boots and `python -m py_compile src/**/*.py` passes."*
There is also no linter or formatter config (no `ruff.toml`, `.flake8`, `setup.cfg`, `pyproject.toml`).

**CI/CD** is a single workflow, [.github/workflows/fly-deploy.yml](.github/workflows/fly-deploy.yml):
push to `dev` → `flyctl deploy --remote-only`, serialized by a `deploy-group` concurrency key. No
build, no lint, no test, no compile check runs in CI. Note that `main` is the default branch and PRs
target it, but **only `dev` deploys** — so `main` and production can diverge.

The one real automated safety net is the **seed gate as a smoke test**: Fly's `release_command`
([fly.toml:24](fly.toml#L24)) runs `python -m src.seed`, which exercises Postgres, Qdrant, yt-dlp,
ffmpeg, CLIP and the full ingest flow end-to-end. If it exits non-zero the deploy aborts and the
previous version keeps serving. It is idempotent, so after the first success it exits in seconds —
which also means **subsequent deploys exercise almost nothing**.

Coverage gaps in critical paths, in the order I'd worry about them:
1. `_fuse()` — the most intricate pure function in the repo (RRF, windowing, best-per-modality,
   cross-modal boost) and the one with a known regression in its history. It is pure and trivially
   testable; nothing tests it.
2. `wfq_claim` fairness and its concurrent-claim semantics.
3. `_validate_citations` — the last line of defense against hallucinated references. Pure, untested.
4. `dedup.dhash` / `_same` thresholds.
5. The `storage.py` provider matrix — 5 providers × 8 operations, verified only by running.
6. `chunk_cues` boundary behavior.

---

## 8. Observations

### Facts (verified in code)

**F1 — `ms_videos.id` is globally unique but not tenant-scoped, and `upsert_pending` never
reassigns `user_id`.** The PK is `yt_<video_id>` for YouTube ([videos.py:123](src/api/videos.py#L123)),
identical across all tenants, and the `ON CONFLICT (id) DO UPDATE` clause
([db.py:86-91](src/db.py#L86-L91)) updates `url`, `storage_key`, `source_hash`, `title`, `status` —
but **not `user_id`**. So if user B registers a YouTube video user A already registered:
B gets a `202`, the row stays owned by A, its status is reset to `pending`, and it is re-ingested.
In fair-dispatch mode the flow runs with A's `user_id` (the dispatcher reads it from the claimed row,
[dispatcher.py:39](src/dispatcher.py#L39)), so B's vectors never exist and B's `GET /api/videos`
never shows it. In FIFO mode the flow runs with B's `uid` ([videos.py:148](src/api/videos.py#L148)),
so vectors land under B while the manifest row belongs to A. This is reachable by any second user who
adds one of the four sample videos, which are seeded under `user_id="default"`.

**F2 — no stale-run reaper; in-flight slots can leak permanently.** `DISPATCH_MAX_INFLIGHT` is
enforced by counting rows in `INFLIGHT_STATUSES` ([db.py:180-187](src/db.py#L180-L187)). The flow
resets status to `failed` only via its `except` block. If a worker is OOM-killed or the machine
dies mid-run, the row stays `embedding` forever and permanently consumes a dispatch slot. I grepped
for a reaper/heartbeat/timeout sweep and found none. With `DISPATCH_MAX_INFLIGHT` defaulting to 2,
two such crashes wedge ingest for the entire deployment until someone edits the DB.

**F3 — read endpoints are unauthenticated and tenancy is self-asserted.** `GET /api/videos`,
`GET /api/videos/{id}`, `POST /api/ask` and `GET /api/llm` carry no `require_auth` dependency, and
`X-User-Id` is an unverified header. Anyone who guesses a tenant id can list its videos and query its
corpus. `config.py:42-45` acknowledges this is a placeholder — I flag it because the README's
"Security notes" discuss presigned uploads and `ADMIN_TOKEN` without stating that reads are open.

**F4 — a single `ADMIN_TOKEN` grants write access to every tenant.** The token check is orthogonal
to `X-User-Id`, so an authorized caller can `PUT /api/llm` or `DELETE /api/videos/{id}` for any
tenant by changing one header. The comparison is also non-constant-time
([videos.py:47](src/api/videos.py#L47)).

**F5 — the UI never sends `Authorization` or `X-User-Id`.** Every `fetch` in
[ui/index.html](ui/index.html) sends at most `Content-Type` (lines 313, 329, 354). Therefore: the UI
always operates as tenant `"default"`, and **setting `ADMIN_TOKEN` — which the README recommends for
any public deploy — breaks upload, register, retry and delete in the UI with 401s.** The two features
are mutually exclusive as shipped. The README's own curl examples hint at this at line 246.

**F6 — SSRF by design in the bring-your-own-model feature.** `PUT /api/llm` accepts an arbitrary
`base_url` (validated only as `http(s)://`, [search.py:74-76](src/api/search.py#L74-L76)) and
`POST /api/llm/test` / `POST /api/ask` then make the API process call it. `CLAUDE.md` notes this is
backend-only and not exposed in the UI, which is accurate — but the endpoint is live and reachable
with the same shared token as everything else. Internal addresses are not blocked.

**F7 — `videos_by_ids` has no `user_id` filter** ([db.py:164-170](src/db.py#L164-L170)), contrary to
the stated "every Postgres row … is user_id-filtered" invariant. Not currently exploitable — its
input ids come from already tenant-filtered Qdrant hits — but it's the one query that would leak if a
caller ever passed ids from elsewhere.

**F8 — dev-only media endpoints trust a query parameter for tenancy.** `GET /api/frame/...?u=` and
`GET /api/video/...?u=` take the tenant from `?u=` ([search.py:154, 167](src/api/search.py#L167)).
They 404 whenever the provider can presign, so this is confined to `STORAGE_PROVIDER=local`, but in
that mode cross-tenant reads are one query-string edit away.

**F9 — schema changes have no migration path.** `init_schema()` runs `CREATE TABLE IF NOT EXISTS`
only. Adding a column to `db.SCHEMA` is a no-op against an existing database, and it will fail at
runtime rather than at boot. No Alembic, no version table, no `ALTER` handling.

**F10 — the two retrieval branches run sequentially, not in parallel.** `CLAUDE.md` says "Both
branches **always** run in parallel." In code they are two consecutive blocking calls on the same
thread ([search.py:115](src/rag/search.py#L115) then [:123](src/rag/search.py#L123)); the
`ThreadPoolExecutor` imported at the top of the file is used only for frame fetching. The *intent*
of the sentence — both branches always execute, there is no query router — is correct; the timing
claim is not. Per-ask latency is the sum of two embed calls plus two Qdrant queries.

**F11 — stale comments claim the worker auto-seeds.** [config.py:251-252](src/config.py#L251-L252),
[samples.py:3-4](src/samples.py#L3-L4) and [examples/quickstart.py:53](examples/quickstart.py#L53) all
say the worker auto-ingests the samples on boot. It does not — [worker.py:10-12](src/worker.py#L10-L12)
explicitly says seeding moved to the one-shot gate, and `main()` never calls it. The gate
(`src/seed.py`) is the only seeding path.

**F12 — `t_sample` is the only unretried stage** ([pipeline.py:67](src/ingest/pipeline.py#L67)),
so a transient ffmpeg or storage hiccup during thumbnail upload fails the whole video, discarding a
completed download.

**F13 — a bare `docker run` of the image skips seeding entirely.** The gate is wired through compose
`depends_on` and Fly's `release_command`, not into any entrypoint.

**F14 — the embedded Qdrant mode (`QDRANT_URL` empty) cannot be shared** between API and worker
processes ([vector_store.py:71-72](src/rag/vector_store.py#L71-L72)); it's a local file store. This is
documented, and it is the default config value, so a fresh cloner running `uvicorn` + `python -m
src.worker` without setting `QDRANT_URL` hits a lock error rather than a clear message.

### Inferences (judgment, not verified by execution)

**I1 — the WFQ dispatcher's fairness guarantee weakens with multiple workers.** Each worker runs its
own dispatcher; the atomic claim prevents double-handout, but two dispatchers computing `slots` from
the same `count_inflight()` snapshot can jointly over-admit. The module says so
([dispatcher.py:18-20](src/dispatcher.py#L18-L20)) and calls it harmless because Prefect still caps
execution — which is right for throughput, but over-admission means more videos sitting `queued`
inside Prefect in FIFO order, which is precisely the fairness the design is buying back.

**I2 — `DISPATCH_MAX_INFLIGHT` defaulting to 2 is a global cap across all tenants.** Combined with F2
(no reaper), this is the most likely production stall: it's not "the queue is slow", it's "the queue
is wedged", and nothing surfaces the difference.

**I3 — frames are passed between Prefect tasks as in-memory JPEG bytes**
(`t_sample` returns `list[Frame]` with `jpeg: bytes`). At `MAX_FRAMES=400` × a 480px JPEG this is
tens of MB per run, ×`WORKER_CONCURRENCY` — comfortable inside the 2GB worker VM
([fly.toml:72](fly.toml#L72)), but raising `MAX_FRAMES` or `THUMB_WIDTH` scales worker RAM linearly,
and Prefect's retry semantics keep the result alive across an `embed-index` retry.

**I4 — the CLIP service is a throughput bottleneck by construction.** The global inference lock
serializes every request, and both the API (query embeddings, on the latency path) and all workers
(image batches, long-running) share it. A large ingest batch can head-of-line-block interactive
search. Splitting query traffic from ingest traffic, or dropping the lock in favor of per-request
model copies, is the obvious first scaling move.

**I5 — the `_masked` LLM settings endpoint is unauthenticated** (F3) and returns `base_url` plus the
last four characters of the key. Minor on its own, useful to an attacker enumerating tenants.

**I6 — Fly's `auto_stop_machines` on the API process** ([fly.toml:58-60](fly.toml#L58-L60)) means the
first request after idle pays a cold start that includes `init_schema()` + two Qdrant
`ensure_collection` round-trips in the lifespan hook. Not a correctness issue; it will look like a
mysterious multi-second first request.

### Things a new engineer will trip over

1. Setting `ADMIN_TOKEN` breaks the UI (F5).
2. Adding a column to `db.SCHEMA` appears to work and silently doesn't (F9).
3. Converting `frames.py` to `from ..config import ...` silently breaks seed-time frame limits
   (§6, Configuration).
4. Moving `t_transcript` before `t_embed_index` silently deletes all transcript vectors (§2.2).
5. The default `QDRANT_URL=""` means embedded mode, which two processes cannot share (F14).
6. `WORKER_CONCURRENCY` is the one env var not in `config.py` (§6).
7. `LLM_PROVIDER=anthropic` requires manually installing the commented-out dependency (§5).
8. `python examples/quickstart.py` is the fastest way to exercise the whole pipeline with no
   services — it is not obvious from the README that it needs no worker.

---

## 9. Unverified / could not determine

- **Nothing was executed.** No tests were run, no services started, no deployment inspected. All
  behavioral claims are read from source.
- **Prefect Cloud configuration** — work pools, deployment concurrency limits, schedules,
  notification policies, and whether `PREFECT_API_URL` points at Cloud or a self-hosted server in
  practice. None of this is in the repo; `flow.serve()` implies the default process work pool but I
  could not confirm the live workspace setup.
- **Actual production values** — `.env` is gitignored; I only read `.env.example`. Which
  `STORAGE_PROVIDER`, LLM model, or Qdrant tier is deployed is unknown.
- **Whether the Fly app is currently deployed** and whether the `dev`→`main` divergence noted in §7
  matters in practice.
- **Retrieval quality.** The thresholds (`CONFIDENCE_THRESHOLD=0.2`, `TEXT_CONFIDENCE_THRESHOLD=0.35`,
  `CROSS_MODAL_BOOST=1.5`, `FUSION_WINDOW_S=15`) are documented with plausible reasoning in
  `config.py` but there is no eval set, benchmark, or measurement in the repo. I cannot say whether
  they are tuned or guessed.
- **Real-world scale.** No load test, no metrics, no data on corpus size, so all performance
  statements above are structural (what the code must do), not measured.
- **`ui/index.html` was read only via targeted greps** for network calls, headers, external
  resources and polling — I did not audit its 445 lines of rendering logic. The claim that it sends
  no auth/tenant headers rests on grepping every `fetch(` call site and the `headers` keyword;
  it is solid but not a line-by-line read.
