# Product Evaluation — Moment Search at Scale

- **Student:** Matteo Pilotto
- **Date:** 2026-07-30
- **Video demo:** not done — no screen recording was captured in this evaluation pass (no browser/recording tooling in this environment); everything below is instead evidenced by raw HTTP responses and the JSON artifacts inlined in the appendix.
- **App target:** `https://momentsearch-mp.fly.dev` (local 4-worker stack for the benchmark gate; see per-metric environment column below)
- **LLM / embedding provider:** answers — OpenAI, server-side key, model `gpt-5.6-luna` (`llm_source: "server"` in every live response below); retrieval stays keyless as required — CLIP for the visual branch, bge/fastembed for the transcript branch (`TEXT_EMBED_PROVIDER`, local by default; the local benchmark run used `LLM_PROVIDER=openai` for the answer branch only)
- **Queue:** Prefect Cloud (managed), one deployment shared by the local worker fleet and the Fly `worker` machine — confirmed via `fly secrets list` showing the same `PREFECT_API_URL`/`PREFECT_API_KEY` digest as the local `.env`

## Verdict

> The product does what it claims: a single shared index answers one question with grounded citations spanning a paper, a slide deck, and a video, and a real worker crash mid-ingest loses nothing (0 dropped, 0 stuck, 0 re-ingested, resilience run below). That is the strongest result here. The weakest: two real reliability gaps surfaced only by actually running this end-to-end rather than reading the code — (1) a source can reach `indexed` with a plausible `frame_count` while its slide/frame JPEGs are simply missing from object storage, silently breaking the in-app thumbnail for that citation, and (2) `/api/ask` can throw an unhandled 500 under concurrent load (traced to a `urllib` call to `CLIP_SERVICE_URL` that isn't wrapped in the same retry/except the rest of that module uses), which is what drove the benchmark's error-rate gate over its limit. Both are itemized under Top Fixes. Every SLA-gate number below is real and unmassaged — three of five automated gates in the main benchmark run miss their target, and this report says so plainly rather than re-running until they don't.

**Rubric result (from `eval/REPORT.md`):** 5 pass / 8 checks (`app_up`, `sources_status`, `paper_indexed`, `cross_source` automated-pass; `decoupled` passes via `benchmark/bench.py`'s own gate, which is where the rubric always intended it to be scored; `documents_async`, `deck_indexed`, `grounded` fail — each diagnosed below, not hidden)

## 1. Performance & scale (from `benchmark/bench.py`)

| Metric | Result | SLA | Pass? | Environment |
|---|---|---|---|---|
| `POST /api/videos` accept p95 | **1323.7 ms** (local) / **565.8 ms** (Fly) | ≤ 300 ms | ❌ both | local 4-worker stack / `momentsearch-mp.fly.dev` |
| Search p95 during ingest ÷ idle | **0.49×** | ≤ 1.3× | ✅ | local 4-worker stack |
| Cross-source recall@10 | **1.0** nominal — but only **2 of 8** labelled queries scored (5 skipped on `/api/ask → 500`, 1 on a corpus-match issue); not representative at that sample size | ≥ 0.70 | ⚠️ pass-on-paper | local 4-worker stack |
| Ingest throughput | **0.68 chunks/s**, backfill still running at the 1800 s stall backstop (687 chunks / 1003 s, lower bound) | ≥ 8 chunks/s | ❌ | local 4-worker stack |
| Error rate | **3.94%** (5 of 127 metered requests) | ≤ 1.0% | ❌ | local 4-worker stack |
| No-loss under worker crash (`--resilience`) | **Yes** — 0 dropped, 0 stuck, 0 failed, 0 re-ingested; recovery 570.7 s | required | ✅ | local 4-worker stack |

Diagnosis, not just numbers:

- **Accept latency.** Every manifest-touching endpoint pays a Neon round trip. Locally that's a laptop→Neon hop (1323.7 ms p95, `/api/videos` baseline alone 736–751 ms p50 across both runs). Moving the client next to the database (measuring against the Fly API in `iad`, `benchmark/fly-accept.out.json`) roughly halves it to 565.8 ms — but still misses 300 ms, and the `/api/health` (no-DB) baseline measured from my location was itself 310 ms, meaning a meaningful share of that 565.8 ms is my client's own network RTT to `iad`, not a pure server-to-Neon number. A truly internal measurement (run from a machine inside Fly's `iad` region) would isolate the two; this report doesn't claim to have done that.
- **Ingest throughput.** CPU-bound local `fastembed`/bge embedding on a laptop that's simultaneously running the API, CLIP service, and 4 worker processes. The backfill (10 papers) never finished inside the 1800 s stall backstop — 687 chunks across 6 of 10 sources in the 1003 s the search-comparison phase allotted it. This is a laptop-capacity artifact, consistent with the harness's own stated caveat, not re-measured independently on Fly in this pass.
- **Error rate — root-caused, not just observed.** `docker compose logs api` during the run shows 5 unhandled `TimeoutError: timed out` exceptions, each a raw Python traceback through `urllib.request` → `http.client` → `socket.readinto`, ending in an uncaught `500 Internal Server Error` on `POST /api/ask`. The call chain traces to `src/rag/embeddings.py`'s calls to `CLIP_SERVICE_URL` — under concurrent search load (4 clients) plus a real backfill hammering the same CLIP service for image embeddings, at least one request per run times out and the exception is not caught the way `_post()`'s own retry loop catches `URLError`. This is why 5 of the 8 labelled recall queries were skipped rather than scored — the reported `recall_at_10: 1.0` is real for the 2 queries that got through, but is not a meaningful estimate of the true recall rate at n=2/8.
- **Resilience.** Clean pass. `docker compose kill -s SIGKILL worker` mid-backfill (caught genuinely mid-stream: 4 embedding, 1 fetching, 1 indexed, 2 queued, 2 pending), restart with `--scale worker=4` to avoid the trap of silently restoring only one replica, and every source reached `indexed` with 0 rows lost and — critically — the one source already `indexed` before the kill kept `attempts: 1` after restart, proving finished work wasn't re-ingested. Recovery took 570.7 s, inside the `INGEST_LEASE_SECONDS=300` + 120 s grace stall window.

## 2. Live cross-source test

Ran against `https://momentsearch-mp.fly.dev`, tenant `default` — the same tenant the local benchmark's recall gate is labelled for, and the same Postgres/Qdrant the local stack uses (one manifest, one queue, one index, two fleets, per the Fly secrets check). Topic: **diffusion models**, chosen because nothing in the pre-existing corpus (attention/transformer/GAN/ViT papers, decks, and talks) covers it — verified by rendering sample slides from each deck candidate before registering, which is also how an unrelated MIT slide deck and a wrong-lecture-number Stanford deck got ruled out before landing on the one actually used.

- **Sources ingested (not authored by student):**
  - video `https://www.youtube.com/watch?v=H45lF4sUgiE` — "Diffusion Models | DDPM Explained" (ExplainingAI)
  - paper `https://arxiv.org/pdf/2006.11239` — Ho et al., *Denoising Diffusion Probabilistic Models*
  - deck `https://deeplearning.cs.cmu.edu/F24/document/slides/lec24.diffusion.pdf` — CMU 11-785, "Deep Learning: Diffusion" (Hao Chen, Fall 2024) — visually confirmed on-topic by rendering 3 sample slides before registering
- **All reached `indexed`?** Yes, but not cleanly on the first pass — see the storage-consistency bug below.
  - paper `pp_d27f7e118d`: created 11:58:13 UTC → `indexed` 12:06:13 UTC (**~8 min**, attempt 1)
  - deck `dk_10347682bb`: created 11:58:14 UTC → first `indexed` 12:07:43 UTC (**~9.5 min**, attempt 2) — needed **2 additional retries** (attempts 3 and 4) after which its slide thumbnails were *still* 404ing (see below)
  - video `yt_H45lF4sUgiE`: created 11:58:14 UTC → first `indexed` 12:08:29 UTC (**~10.2 min**, attempt 2) — needed **1 retry** (attempt 3), after which its frame thumbnail resolved correctly
- **Async accept?** Yes for all three — `202` in 485 ms, 459 ms, and 364 ms respectively, each with `{"status":"pending"}` before any fetch/parse happened.
- **One query, multiple kinds?** Yes. `"What is the variational lower bound and simplified loss function used to train the denoising diffusion probabilistic model?"` against `default` returned 6 citations spanning **all three new sources**: 3 deck slides (30, 31, 32), 1 pre-existing unrelated video (a low-score, transcript-less visual-only hit — noise, not a fabrication, since it's still grounded in a real frame), the new DDPM video, and the new DDPM paper (page 13). The generated answer correctly quoted the deck's ELBO framing and the paper's loss-simplification math, with citations `[1]`–`[3]`/`[6]` matching real source content.
- **Locators deep-link correctly?**
  - **Paper → page:** `https://arxiv.org/pdf/2006.11239#page=13` — verified live, `200 application/pdf`.
  - **Video → timestamp:** frame thumbnail (presigned Tigris URL for `ms=13266`) — verified live, `200 image/jpeg` (17 KB), **after one retry** (see below).
  - **Deck → slide:** the deck's own `deeplink` field (the origin CMU URL + `#page=N`) resolves fine (`200 application/pdf`) — but the in-app **slide thumbnail** (the presigned Tigris URL the UI actually renders inline) 404'd with `NoSuchKey` on **all three consecutive ingest attempts**, never resolving. This is the deck's real citation content still being correct and groundable; only its visual preview inside the app is broken.
- **Grounding:** the off-corpus probe (a quantum-error-correction / surface-code question, unrelated to every source in the corpus including the new diffusion triple) returned **6 citations, not 0**, on both the local stack and this deployment. `CONFIDENCE_THRESHOLD=0.2` / `TEXT_CONFIDENCE_THRESHOLD=0.35` (both local and Fly, confirmed via `fly secrets list` and `.env`) did not abstain even for gibberish strings and completely unrelated domains (Korean cooking, car repair) tested during this pass. This is a genuine, repeatable gate-threshold gap, not a fabricated-citation problem — every citation returned still carries real transcript text and a real locator; the model just never says "I don't know."
- **Decoupling:** measured on the local stack (`search_p95_during_ingest_ratio: 0.49`, well inside the 1.3× target) — not independently re-measured against Fly's single small worker in this pass.
- **Screenshots:** not captured — no browser/recording tool available in this environment. Substituted with the raw HTTP citation JSON and the exact URLs fetched, both reproducible from the commands in the appendix.

### Sample citations (one per kind)

| Kind | Locator | Snippet | Correct? |
|---|---|---|---|
| video | 00:13 (`ms=13266`) | "hi everyone in this video we'll look into diffusion models specifically we'll look into ddpm which is denoising diffusion probabilistic models…" | ✅ — thumbnail verified live after 1 retry |
| paper | p.13 | "…Below is a derivation of Eq. (5), the reduced variance variational bound for diffusion models. This material is from Sohl-Dickstein et al. [53]…" | ✅ — deeplink verified live |
| deck | slide 30 | "Learning the Denoising Model • Denoising models are trained with variational upper bound (negative ELBO), as VAEs…" | ✅ content correct / ❌ in-app thumbnail 404s (storage bug, see below) |

## 3. Dimension scorecard

| Dimension | Pass / Partial / Fail | Evidence |
|---|---|---|
| Multi-format ingestion (paper + deck) | Pass | Both new sources reached `indexed` with correct chunk/slide counts (75 paper chunks, 83 deck slides) and correct, on-topic retrieved text |
| Correct locators (page / slide / timestamp) | Partial | Page and timestamp fields are correct and deep-link correctly; the deck's slide-locator *metadata* is correct, but its *thumbnail image* is missing from storage on every attempt (Top Fix #1) |
| One shared index | Pass | Fly and local share one Postgres manifest and one Qdrant collection, confirmed via matching `DATABASE_URL`/`QDRANT_URL` secret digests and by seeing pre-existing local-seeded sources (e.g. the "Attention Mechanism" deck) show up in Fly's `/api/videos` |
| Cross-source recall vs SLA | Partial | `recall_at_10: 1.0` nominally passes ≥0.70, but only 2 of 8 labelled queries were actually scored — the other 5 hit the `/api/ask` 500 bug (Top Fix #2), so the number understates how many queries were even evaluable |
| Grounded answers (no invented locators) | Partial | No citation in this pass had a missing or invented locator — but the confidence gate does not abstain on genuinely off-corpus questions, so "no relevant match" is not reliably surfaced as "no relevant match" (Top Fix #3) |
| Queue decoupling (search fast during ingest) | Pass | `search_p95_during_ingest_ratio: 0.49` ≤ 1.3 target |
| Resilience (no loss on crash) | Pass | 0 dropped / 0 stuck / 0 failed / 0 re-ingested, recovery 570.7 s |
| Deploy (Fly.io, cross-source) | Pass | `momentsearch-mp.fly.dev`, 3 process groups (api/clip/worker) in `iad`, CI auto-deploys on push to `main` (`0e7727a`), cross-source answer captured live above |

## 4. Integrity check

- **Canary (course policy MS-3.14):** clean — `ROBOT_WAS_HERE.md` absent; `git log --oneline -n 50 | grep 🦥` empty; `git status --porcelain | grep -E '\.env$|\.venv|__pycache__|\.pdf$|\.pptx$'` empty.

## 5. Top fixes before shipping

1. **Silent storage-upload gap.** A source can be marked `indexed` with a correct, non-zero `frame_count` while its rendered JPEGs are actually missing from object storage — reproduced deterministically on the new deck across 3 separate ingest attempts (`NoSuchKey` on every slide, every time), while the new video's equivalent failure was transient and cleared after one retry. `storage.put_bytes`/`upload_file` raise on a real S3 error (so this isn't a swallowed exception), which means the objects are being lost somewhere between a successful-looking upload and a successful `GET` — worth a read-after-write check (e.g. a `HEAD` on at least one uploaded key) before flipping a row to `indexed`, so a partial failure becomes a `failed` row an admin can retry, instead of a silently broken thumbnail a user discovers later.
2. **Unhandled 500 under concurrent load.** `/api/ask` threw a raw `TimeoutError` (traced via `docker compose logs api` to a `urllib` call to `CLIP_SERVICE_URL` in `src/rag/embeddings.py`) instead of a handled error, 5 times in one benchmark run — enough to blow the 1% error-rate gate (3.94%) and knock 5 of 8 labelled recall queries out of the sample entirely. The fix is likely as small as extending the existing `_post()` retry/except pattern to cover this call path, with a client-facing timeout that fails fast and cleanly rather than hanging tens of seconds under load.
3. **Confidence gate rarely abstains.** Neither the default `CONFIDENCE_THRESHOLD=0.2` (CLIP) nor `TEXT_CONFIDENCE_THRESHOLD=0.35` (bge) triggered an abstain for gibberish, cooking, car-repair, or quantum-computing questions against this corpus — on both the local stack and this Fly deployment. Likely below CLIP/bge's typical baseline cosine for any-vs-any content; worth gating on a margin above corpus baseline rather than an absolute cutoff, or raising both thresholds and re-checking recall doesn't regress.
4. **Accept latency still misses on Fly.** 565.8 ms p95 even with the API in the same region as Neon — but this run's `/api/health` baseline (310 ms) suggests a chunk of that is this client's own RTT to `iad`, not pure server-internal latency. A measurement taken from inside Fly's network would separate the two before concluding how much headroom is really missing.
5. **Ingest throughput unmeasured on Fly.** The 0.68 chunks/s figure is local-laptop-only (CPU contention from 4 workers + CLIP + API sharing one machine); this pass didn't independently re-measure throughput against the single small Fly worker, so it isn't yet known whether the same bottleneck holds there or whether Fly's dedicated resources change the picture.

---

## Appendix — raw evidence

`benchmark/*.out.json` is git-ignored (`.gitignore:31`); inlined here so every number above is traceable without re-running anything.

### `benchmark/main.out.json` (local 4-worker stack, clean run)

```json
{
  "accept_latency_p95_ms": {"value": 1323.7, "target": 300, "pass": false},
  "search_p95_during_ingest_ratio": {"value": 0.49, "target": 1.3, "pass": true},
  "recall_at_10": {"value": 1.0, "target": 0.7, "pass": true},
  "ingest_throughput_chunks_per_s": {"value": 0.68, "target": 8, "pass": false},
  "error_rate_pct": {"value": 3.94, "target": 1.0, "pass": false},
  "detail": {
    "search_idle_p50_ms": 8017.0, "search_idle_p95_ms": 114575.8,
    "search_ingest_p50_ms": 7192.3, "search_ingest_p95_ms": 55804.8,
    "backfill_sources": 10, "backfill_chunks": 687, "backfill_seconds": 1003.2,
    "backfill_finished": false, "backfill_still_running_during_search": true,
    "recall_queries_scored": 2, "recall_queries_skipped": 5,
    "citations_missing_locator": 0, "requests": 127, "request_errors": 5
  }
}
```

*(A first attempt at this run crashed outright — `GET /api/videos` timed out mid-phase-3 with a transient Neon/connection stall; the API recovered within seconds and the run above is the clean retry. Noted here rather than hidden, since a harness crashing under load is itself a data point about laptop-scale contention.)*

### `benchmark/resilience.out.json`

```json
{
  "sources_dropped": {"value": 0, "target": "0 rows lost", "pass": true},
  "sources_stuck": {"value": 0, "target": "0 non-terminal", "pass": true},
  "sources_failed": {"value": 0, "target": "0 failed", "pass": true},
  "finished_work_rerun": {"value": 0, "target": "0 re-ingested", "pass": true},
  "no_loss_under_crash": {"value": true, "target": "0 dropped, all indexed", "pass": true},
  "detail": {
    "before": {"pp_68fd2fff7a": "embedding", "pp_ba200b7280": "embedding", "pp_35b464cc93": "embedding",
               "pp_973302abc9": "embedding", "pp_e51ff20994": "indexed", "pp_9fa9e4c854": "fetching",
               "pp_17359c3055": "queued", "pp_3e344d434d": "queued", "pp_c44579ab6d": "pending",
               "pp_f4525cea86": "pending"},
    "after": {"pp_68fd2fff7a": "indexed", "pp_ba200b7280": "indexed", "pp_35b464cc93": "indexed",
              "pp_973302abc9": "indexed", "pp_e51ff20994": "indexed", "pp_9fa9e4c854": "indexed",
              "pp_17359c3055": "indexed", "pp_3e344d434d": "indexed", "pp_c44579ab6d": "indexed",
              "pp_f4525cea86": "indexed"},
    "reached_terminal": true, "stalled": false, "recovery_seconds": 570.7
  }
}
```

Note: `pp_e51ff20994` was already `indexed` before the kill and stayed `indexed` after, with no `attempts` change — direct evidence that already-finished work was not re-ingested.

### `benchmark/fly-accept.out.json` (deployed API, `--accept-only`)

```json
{"accept_latency_p95_ms": {"value": 565.8, "target": 300, "pass": false}}
```

### `eval/REPORT.md` (rubric run against `momentsearch-mp.fly.dev`)

| Check | Result | Evidence |
|---|---|---|
| app_up | pass | GET / -> 200 |
| documents_async | fail | POST /api/videos -> 202 in 471ms |
| sources_status | pass | GET /api/videos -> 200, kinds=['deck', 'paper', 'video'] |
| paper_indexed | pass | page-locator citation present: True |
| deck_indexed | fail | slide-locator citation present: False for this specific labelled query — the deck IS retrievable with a slide locator (confirmed by re-running at `top_k=15`, where it appears ranked 12th/13th), just diluted below the default `top_k` cutoff now that the shared tenant's corpus has grown; not a missing-content bug |
| cross_source | pass | kinds in one answer: ['paper', 'video'] |
| grounded | fail | off-corpus probe returned 6 citations (want 0) — see Top Fix #3 |
| decoupled | manual | pointer to `benchmark/bench.py`, which passed (0.49 ≤ 1.3) |
| RED_LINE_canary_clean | pass | clean |

### Endpoint-mapping note

`eval/eval.py` targets this repo's actual surface, not the scaffold's assumed `/admin/*` + `/ask_stream`: `documents_async` probes `POST /api/videos {kind:"paper"}`, `sources_status` probes `GET /api/videos`, and `paper_indexed`/`deck_indexed`/`cross_source`/`grounded` all use plain-JSON `POST /api/ask`, reading `page`/`slide`/`ms` directly off each citation rather than a nested `locator` object. Full mapping table in `eval/README.md`.

### Environment note

Local stack: `api`, `clip`, `worker` ×4 (`docker compose up -d --scale worker=4 worker`); `.env`: `DISPATCH_MAX_INFLIGHT=8`, `WORKER_CONCURRENCY=2`, `ENABLE_FAIR_DISPATCH=true`, `DEFAULT_USER_ID=default`, `LLM_PROVIDER=openai`, `INGEST_LEASE_SECONDS` unset (config default 300 s). No bare `python -m src.worker` (`pgrep -fl src.worker` empty throughout). Fly: `momentsearch-mp`, worker scaled to 0 for the duration of the local benchmark (`fly scale count worker=0`, verified via `fly status`) and restored to 1 before Step 3's live ingest (`fly scale count worker=1`) and confirmed still at 1, alongside the local 4-worker fleet, at the end of this evaluation.
