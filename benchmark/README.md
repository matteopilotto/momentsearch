# Benchmark — the SLA gate

`bench.py` measures the running app and exits non-zero if any target in
[`sla.json`](sla.json) is missed. Nothing here estimates: every number comes
from HTTP calls against a live API, a real backfill through the real workers,
and a real `SIGKILL`.

```bash
docker compose up --build          # the app must be up first

python benchmark/bench.py                              # accept latency, ingest-vs-search, recall, throughput
python benchmark/bench.py --resilience                 # kill a worker mid-ingest, assert no loss
python benchmark/bench.py --json benchmark/run.out.json # machine-readable (git-ignored)
```

Waits use **stall detection**, not fixed timeouts: `poll_until` fingerprints
every polled row as `(status, progress, frame_count, attempts, updated_at)`
and concludes as soon as nothing in that set changes for `--stall-seconds`,
instead of always burning the full `--timeout` (a 1800s backstop that's only
ever hit if stall detection itself fails to fire). `--stall-seconds` must
exceed the workers' crash-recovery lease — a row a worker died on sits quiet
until its lease expires and the dispatcher reclaims it, and declaring a stall
inside that window is a false "stuck" verdict, not a real one. Pass
`--lease-seconds` matching the workers' `INGEST_LEASE_SECONDS` (default 300)
and `--stall-seconds` defaults to `lease_seconds + 120`; override it directly
if you want a tighter or looser margin.

Env: `BASE_URL` (default `http://localhost:8000`), `ADMIN_TOKEN` (sent as a
Bearer token when set).

## What each gate proves

| Gate | Target | How it's measured |
|---|---|---|
| `accept_latency_p95_ms` | ≤ 300 | 30 `POST /api/videos` probes. If the request ever parsed the PDF this would be seconds, not milliseconds. The probe rows are deleted again immediately, well inside the dispatcher's tick, so no worker ever picks them up. |
| `search_p95_during_ingest_ratio` | ≤ 1.3 | The same question set is timed twice — once idle, once while a real backfill drains — and the p95s are divided. This is the decoupling proof. |
| `recall_at_10` | ≥ 0.70 | The labelled queries in [`queries.jsonl`](queries.jsonl), scored on the citations `/api/ask` returns. |
| `ingest_throughput_chunks_per_s` | ≥ 8 | Chunks indexed by the backfill ÷ wall clock, from the first `202` to the last terminal status. |
| `error_rate_pct` | ≤ 1.0 | Non-2xx share of every metered request in the run. |
| `no_loss_under_crash` | 100% | `--resilience` only; see below. |

## Two tenants, on purpose

The backfill is registered to the **bench tenant** (`--bench-user`, default
`bench`); search and recall are measured against the **corpus tenant**
(`--search-user`, default `$DEFAULT_USER_ID`). They share the workers, the API
process and the Qdrant collection — but not a tenant, which is exactly the
production shape the SLA is about: an admin backfilling while a user searches.

The bench tenant is **purged before every run** (`DELETE /api/videos/{id}` for
every row it owns) so each run re-ingests from scratch instead of being
dedup-skipped by its own previous run. `bench.py` refuses to run if
`--bench-user` equals `--search-user`.

## The labelled query set

[`queries.jsonl`](queries.jsonl) is one JSON object per line. Labels never name
an id — a paper's or deck's id is a uuid minted at registration and differs on
every install — so each expectation matches on `kind` plus a substring of the
source's url or title:

```jsonc
{"q": "How are query, key and value vectors used to compute attention?",
 "expect": [{"kind": "video", "match": "eMlx5fFNoYc"},
            {"kind": "paper", "match": "1706.03762"},
            {"kind": "deck",  "match": "Attention Mechanism"}]}
```

recall@10 is the mean over queries of *expected sources found in the top 10
citations ÷ expected sources*. A query whose labels don't resolve to exactly
one **indexed** source each is reported and **excluded** from the score, so an
un-ingested corpus shows up as "skipped", never as bad retrieval. Re-point the
labels at whatever you have indexed; keep at least one query per kind and one
that genuinely spans all three.

`bench.py` also checks that every returned citation carries the locator its
kind promises (`ms` / `page` / `slide`) and reports any that don't.

## The resilience run

```bash
python benchmark/bench.py --resilience
```

It registers the backfill, waits until the queue is genuinely **mid-stream**
(at least one source `indexed` *and* at least one still being worked on — so
the kill lands on live work, not an idle or already-drained queue), then:

```bash
docker compose kill -s SIGKILL worker     # --kill-cmd
sleep 5                                   # --down-seconds
docker compose up -d worker               # --restart-cmd
```

and polls until every source is terminal. It then asserts, per source:

- **`sources_dropped`** — no manifest row disappeared
- **`sources_stuck`** — every source reached a terminal status after the restart
- **`sources_failed`** — none ended `failed`
- **`finished_work_rerun`** — no source that was already `indexed` when the
  worker died was ingested again (its `attempts` counter would have moved)

It also reports `recovery_seconds` — wall-clock time from the restart command
to every source reaching a terminal state — so a passing run comes with a
number for "how long did recovery actually take", not just a boolean.

These are the honest limits of an external harness: per-*task* resume inside a
single Prefect run is the orchestrator's business and is visible in the Prefect
Cloud run view, not over HTTP.

> **Run exactly one worker fleet.** `--kill-cmd` must kill *every* process
> serving `ms-ingest-video/ingest`. A stray `python -m src.worker` alongside the
> compose stack will quietly keep draining the queue and the run will "pass"
> without ever having lost its worker. Check with
> `docker compose ps worker` and `pgrep -fl 'src.worker'`.
>
> **`--restart-cmd` must restore the replica count.** `docker compose up -d
> worker` brings back *one* worker, because `--scale` is a CLI flag and not in
> `docker-compose.yml` — so if you scaled up before the run, the restart
> silently shrinks the fleet and everything after the kill drains at a fraction
> of the capacity you measured. Pass the scale through:
> `--restart-cmd "docker compose up -d --scale worker=4 worker"`.

## Sizing the run

`corpus.json` sets the backfill. It must be big enough that the ingest is
**still running** when the during-ingest search window closes, or the ratio
understates contention — `bench.py` prints a warning when the backfill drained
early, and `--search-n` / more corpus entries are the two knobs.

Search is sampled concurrently (`--search-clients`, default 4, against
`--search-n`, default 40) so a phase's numbers come from ~4x the samples in
~1/3 the wall clock, and the reported p95 is a real tail across simultaneous
searchers rather than just the single worst LLM call.

Throughput scales with worker capacity, which is capped by
`DISPATCH_MAX_INFLIGHT` (default `WORKER_CONCURRENCY`, i.e. 2) — the SLA's
"≥ 2 workers, warm" assumes you've scaled to it:

```bash
docker compose up -d --scale worker=3        # and raise DISPATCH_MAX_INFLIGHT to match
```
