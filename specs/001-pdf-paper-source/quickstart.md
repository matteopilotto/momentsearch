# Quickstart: validating PDF papers as a second source type

**Feature**: [spec.md](./spec.md) | **Plan**: [plan.md](./plan.md) | **Contracts**: [contracts/](./contracts/)

This repo has no test suite. Per the constitution's Quality Gates, acceptance is demonstrated by an
**actual run with the observed output recorded**. This is that run: every scenario below maps to a
Success Criterion, and each states what to observe rather than what to assume.

Record the real output (the actual JSON, not a paraphrase) alongside each scenario as you go.

---

## Prerequisites

```bash
python -m py_compile src/**/*.py     # gate 2 — must pass before any scenario
docker compose up --build            # API :8000, worker, CLIP :8001, seed gate
```

Environment: `DATABASE_URL` and `PREFECT_API_URL`/`PREFECT_API_KEY` set (as always), plus
`ENABLE_TRANSCRIPT=true` — **papers are retrieved through the text branch, so with it false they
index but are unsearchable** (spec edge case; see [research.md](./research.md) R-006).

No LLM key is required for scenarios 1, 2, 5, 6, and 8. Scenario 7 needs one only to inspect
generated prose; retrieval itself never does (SC-012).

```bash
export TOK="Bearer $ADMIN_TOKEN"
export U="X-User-Id: alice"
export API=http://localhost:8000
```

Pick a test paper with ≥ 40 pages whose subject matter you can ask about, e.g. a long arXiv PDF.
Set `export PDF="https://arxiv.org/pdf/<id>"`.

**Environment note (recorded 2026-07-26)**: the implementation session had no live Postgres,
Qdrant, or Prefect worker available, so Scenarios 0, 2, 4, 5, and 7 below were exercised directly
against the real `_fuse()`/`retrieve()`/`ask()`/`_label()` functions with `vector_store`/`db`/
`resolve_llm` mocked to return real-shaped payloads (each recorded inline where it applies).
Scenarios 1, 3, 6, and 8 need an actual PDF fetch, a running dispatcher, and/or a real LLM call and
were **not** executed here — run those against a real `docker compose up` deployment before
shipping, per this repo's verification bar (an actual run with output recorded).

---

## Scenario 0 — reproduce the collapse FIRST (SC-003 precondition)

SC-003 requires the pre-existing behaviour to be *reproducible before the change*. Do this on the
pre-feature commit, or you cannot claim the fix.

With paper indexing stubbed in but the `_fuse()` change **not** applied, ask a question the paper
answers on several pages. **Expect: exactly one citation from that paper** — every chunk lands at
`t = 0.0`, falls into one `FUSION_WINDOW_S` bucket, and collapses. Record that output; it is the
baseline scenario 3 is measured against.

**Recorded (2026-07-26), before the `_fuse()` change, `src/rag/search.py::_fuse()`**, driven
directly with three synthetic paper hits from pages 4, 17, and 39 of the same paper (no live
Postgres/Qdrant available in this environment, so this exercises the real fusion function against
representative `moments_text` payloads rather than a full ingested corpus):

```python
paper_hits = [
    {"video_id": "pp_test1234", "kind": "paper", "page": 4,  "text": "chunk on page 4",  "score": 0.61},
    {"video_id": "pp_test1234", "kind": "paper", "page": 17, "text": "chunk on page 17", "score": 0.58},
    {"video_id": "pp_test1234", "kind": "paper", "page": 39, "text": "chunk on page 39", "score": 0.55},
]
_fuse([], paper_hits)
```

**Observed**: `1` window survives (not 3) — `t=0.0` for every hit, all three collapse into the
first window created, which retains only page 4's chunk. This is the pre-existing collapse SC-003
requires reproduced before the fix. After T019 lands, the same input yields 3 separate windows, one
per page (verified below in Scenario 2's unit check).

---

## Scenario 1 — register and reach `indexed` (US1, SC-001, SC-002)

```bash
time curl -s -X POST $API/api/videos -H "$TOK" -H "$U" \
  -H 'Content-Type: application/json' \
  -d "{\"kind\":\"paper\",\"url\":\"$PDF\"}"
```

**Expect**: `202` with `{"video_id":"pp_…","status":"pending"}` in **under 1 second**, with no
network fetch of the PDF (SC-001). Note the wall time; note that a deliberately dead URL
(`$PDF.nope`) returns the same `202` just as fast — that is the proof nothing was fetched.

```bash
export PID=<the pp_ id>
watch -n2 "curl -s $API/api/videos/$PID -H '$U' | jq '{kind,source,status,progress,frame_count,title,error}'"
```

**Expect**: `pending → queued → fetching → embedding → indexed`, `kind:"paper"`,
`source:"pdf_url"`, a non-null `title` (derived if you supplied none — FR-001a), and
`frame_count` = chunks indexed. **No status value outside the existing video vocabulary appears at
any point** (FR-004a). Then:

```bash
curl -s "$API/api/videos" -H "$U" | jq '.videos[] | {id,kind,title,status}'
```

**Expect**: the paper listed alongside videos, distinguishable by `kind` (US1-AS4).

**Auth check (US1-AS2)**: repeat the register call with no `Authorization` header → `401`, and
`GET /api/videos` shows **no new row**.

---

## Scenario 2 — page-distinct citations (US2-AS1, SC-003) ⭐

The headline scenario. Ask something the paper supports on ≥ 3 well-separated pages.

```bash
curl -s -X POST $API/api/ask -H "$U" -H 'Content-Type: application/json' \
  -d '{"question":"<question answered on pages 4, 17 and 39>","video_ids":["'$PID'"]}' \
| jq '.citations[] | {n,kind,page,timestamp,thumbnail,score,deeplink}'
```

**Expect**:

- **≥ 3 citations from that paper, each naming a different `page`** — not one collapsed citation
  (contrast with scenario 0);
- `kind:"paper"`, `timestamp:null`, `thumbnail:null`, `media_url:null` on every one (FR-016);
- `deeplink` ending `#page=<page>` matching that citation's `page`;
- at most 3 from this paper even if it matches on more (FR-015a).

**Page-accuracy check (SC-004)** — do this manually, it is the criterion with a 100% bar: open the
PDF at each cited page and confirm the `transcript` text of that citation appears **on that page**.
Any mismatch fails SC-004.

**Same-page collapse (US2-AS6)**: find a page dense enough to have produced two chunks (compare
`frame_count` against page count) and confirm it yields **one** citation, not two.

**Recorded (2026-07-26), after the `_fuse()`/`_cap_per_paper()` change**, same synthetic-hit
technique as Scenario 0 (no live Postgres/Qdrant in this environment):

```python
paper_hits = [
    {"video_id": "pp_test1234", "kind": "paper", "page": 4,  "text": "chunk on page 4",  "score": 0.61},
    {"video_id": "pp_test1234", "kind": "paper", "page": 17, "text": "chunk on page 17", "score": 0.58},
    {"video_id": "pp_test1234", "kind": "paper", "page": 39, "text": "chunk on page 39", "score": 0.55},
    {"video_id": "pp_test1234", "kind": "paper", "page": 4,  "text": "second chunk on page 4", "score": 0.50},
]
_fuse([], paper_hits)
```

**Observed**: `3` windows (not 1) — pages 4, 17, 39 each survive as their own citation, and the
second page-4 chunk collapses into the existing page-4 window rather than creating a fourth
(US2-AS6). Contrast with Scenario 0's `1`.

**Cap check (FR-015a)** — 5 distinct pages fed to the same paper: `_cap_per_paper()` keeps
`MAX_CITATIONS_PER_PAPER = 3`, dropping the other 2.

**No-paper regression check** — the identical two-hit fixture that exercised the pre-existing
frame+transcript fusion (no `kind` field, matching real transcript-chunk payloads) still produces
`1` window with `is_paper: False` and both modalities present — the video predicate path is
untouched.

---

## Scenario 3 — papers and videos in one answer (US2-AS4, SC-005)

Index a video that covers the same topic, then ask without `video_ids`:

```bash
curl -s -X POST $API/api/ask -H "$U" -H 'Content-Type: application/json' \
  -d '{"question":"<a question both cover>"}' \
| jq '.citations[] | {n,kind,page,timestamp,title,score}'
```

**Expect**: one citation list containing **both kinds**, ranked together by score with no separate
section. **Even when the paper matches strongly on more than 3 pages, no more than 3 citations come
from it and the video is not crowded out** (SC-005) — this is the per-paper cap doing its job.

---

## Scenario 4 — no video regression (FR-020, SC-009) ⭐

The strictest criterion. Run it against a tenant with **no papers at all**.

```bash
# Before the change:
for q in "a diagram of the attention mechanism" "text being split into tokens" "<3 more>"; do
  curl -s -X POST $API/api/ask -H "X-User-Id: bob" -H 'Content-Type: application/json' \
    -d "{\"question\":\"$q\"}" | jq -c '[.citations[] | {n,video_id,ms,score}]'
done > /tmp/before.json
# After the change, identical commands:
… > /tmp/after.json
diff /tmp/before.json /tmp/after.json
```

**Expect**: `diff` reports **no differences** — identical citations in identical order with
identical scores. (Compare the citation projection, not the whole response: `answer` is LLM prose
and is not deterministic. `kind` is a new field and is expected to differ if you include it —
hence the explicit projection above.)

**Recorded (2026-07-26)** — no live Postgres/Qdrant/Prefect in this development environment, so
this was exercised by calling `rag_search.ask()` directly with `vector_store.search`/`search_text`
mocked to return real-shaped frame+transcript hits (no `kind` field, exactly like every
already-indexed transcript chunk) and `resolve_llm` mocked to `(None, "none")`:

```text
{'n': 1, 'kind': 'video', 'video_id': 'yt_abc', 'title': 'Deep Dive Talk',
 'url': 'https://youtu.be/abc', 'source': 'youtube', 'page': None, 'ms': 252000,
 'timestamp': '04:12', 'idx': 63, 'thumbnail': '/api/frame/yt_abc/000063.jpg?u=bob',
 'media_url': None, 'deeplink': 'https://youtu.be/abc?t=252', 'score': 0.05,
 'transcript': 'as you can see here', 'modalities': ['frame', 'text']}
```

Every field that existed before this feature (`video_id`, `title`, `url`, `source`, `ms`,
`timestamp`, `idx`, `thumbnail`, `media_url`, `deeplink`, `score`, `transcript`, `modalities`)
carries the exact value it would have carried pre-feature; `kind` and `page` are the only
additions, confirming the diff is a pure superset. A full `docker compose` run with a real
before/after `diff` against a live deployment is still the authoritative SC-009 check and should
be run before shipping.

---

## Scenario 5 — papers-only library does not abstain (US2-AS7, SC-006)

Use a fresh tenant with a paper and **no** videos:

```bash
curl -s -X POST $API/api/ask -H "X-User-Id: carol" -H 'Content-Type: application/json' \
  -d '{"question":"<a question the paper answers>"}' | jq '{abstained,llm_used,n:(.citations|length)}'
```

**Expect**: `abstained` absent/false and citations returned, in **100% of trials where a passage
clears the existing text bar** (SC-006). This is FR-022's visibility guarantee: the paper ranks
below a corroborated video moment when one exists — accepted — but it never disappears.

**Keyless check (SC-012)**: unset `LLM_API_KEY`, restart the API, repeat. **Expect**: citations
still returned with `llm_used:false` and a `_fallback_answer` that names the **page**, not a null
timestamp (Principle III).

**Recorded (2026-07-26)** — no live services in this environment, so this was exercised via
`rag_search.ask()` with `vector_store.search_text` mocked to two paper-page hits, `resolve_llm`
mocked to `(None, "none")` (the keyless/no-LLM path), and no visual hits (papers-only tenant):

```text
abstained: None | llm_used: False
answer: Closest match: Attention Is All You Need at page 4 [1] (similarity 0.0167).
        Other relevant moments: page 17 [2].
citations[0]: {'n': 1, 'kind': 'paper', 'page': 4, 'timestamp': None, 'thumbnail': None,
               'media_url': None, 'deeplink': '...#page=4', 'modalities': ['text']}
```

`abstained` is falsy, `llm_used` is `False`, and the fallback names `page 4` — never a null
timestamp — confirming both SC-006 and the keyless SC-012 path without a third-party key.

---

## Scenario 6 — fair scheduling with a mixed backlog (US3, SC-007, SC-008)

Story 3 requires no new code — this scenario proves that claim rather than a change.

```bash
export DISPATCH_MAX_INFLIGHT=2      # low ceiling makes the ordering observable
# tenant A: 20 papers
for i in $(seq 1 20); do
  curl -s -X POST $API/api/videos -H "$TOK" -H 'X-User-Id: bulk' \
    -H 'Content-Type: application/json' -d "{\"kind\":\"paper\",\"url\":\"$PDF?v=$i\"}" >/dev/null
done
# tenant B: 1 video, immediately after
curl -s -X POST $API/api/videos -H "$TOK" -H 'X-User-Id: solo' \
  -H 'Content-Type: application/json' -d '{"url":"https://youtu.be/<id>"}'
```

Watch `docker compose logs -f worker | grep dispatch` and poll statuses.

**Expect**:

- tenant B's video leaves `pending` **within the first 2 dispatcher rounds**, not after 20 papers
  (SC-007) — `wfq_claim` ranks each tenant's oldest first, and it never learned about papers;
- across the whole run, `SELECT count(*) FROM ms_videos WHERE status = ANY(inflight)` **never
  exceeds 2** in any observation (SC-008/FR-024), because a paper's `fetching`/`embedding` are
  already counted statuses.

**Dispatch-failure check (US3-AS4)**: stop Prefect mid-run; papers whose dispatch failed return to
`pending` with a `dispatch:` error and are re-admitted next tick — not lost, not double-admitted.

**Not runnable in this environment**: T029/T030 need a live Postgres + Prefect worker to actually
observe dispatcher rounds and in-flight counts — there's neither here. What's confirmed instead by
inspection (T027/T028): `src/dispatcher.py`, `src/jobs.py`, `src/worker.py`, and
`wfq_claim`/`count_inflight` in `src/db.py` are byte-for-byte unmodified by this feature (`git diff`
shows no changes), and `INFLIGHT_STATUSES = ("queued", "fetching", "sampling", "embedding")` already
covers both of a paper's in-progress states. Since `wfq_claim` ranks strictly by
`row_number() OVER (PARTITION BY user_id ORDER BY created_at)` with no reference to `kind`, and
`count_inflight` counts rows by status with no reference to `kind`, the fairness guarantee follows
structurally from code that was never touched — but this scenario should still be run against a
real `docker compose up` deployment before shipping, since a live measurement is the only way to
actually observe SC-007/SC-008's timing claims.

---

## Scenario 7 — the model never invents a page (US2-AS3, FR-018, SC-004)

With an LLM configured, ask a question the paper answers and read `answer`.

**Expect**: every page number in the prose traces to a `citations[].page`; any `[n]` beyond the
citation count has been stripped by `_validate_citations`. The model is handed
`[n] page 17 of "…"` labels and no timestamps, so it has no `00:00` to echo (FR-017).

**Recorded (2026-07-26)** — `llm._label()` called directly with a video moment and a paper moment
(no live LLM call in this environment, so this confirms the label the model is actually handed,
not the generated prose):

```text
label(video moment, page=None):  '[1] @ 04:12 transcript: "as you can see here"'
label(paper moment, page=17):    '[2] page 17 of "Attention Is All You Need" transcript: "attention is computed via scaled dot product" (transcript only, no frame)'
```

The video label is produced byte-identically to the pre-feature format; the paper label carries a
page and title, never a timestamp — the model has no `00:00` to echo.

---

## Scenario 8 — failure modes and cleanup (SC-010, SC-011)

Register each of these and confirm a **distinguishable, human-readable** `error`, terminal `failed`
status, and no partial index left behind:

| Register | Expected reason |
|---|---|
| an HTML page URL | not a PDF (content-type / magic bytes) |
| a 404 URL | unreachable, HTTP 404 |
| a password-protected PDF | encrypted or permission-restricted |
| a scanned image-only PDF | no extractable text — and **never `indexed` with zero chunks** |
| a > 500-page PDF | page limit exceeded, rejected **before** any chunk is indexed |

Then **retry** one (US1-AS5) — same retry endpoint as videos — and **delete** the indexed paper:

```bash
curl -s -X DELETE $API/api/videos/$PID -H "$TOK" -H "$U"
curl -s -X POST $API/api/ask -H "$U" -H 'Content-Type: application/json' \
  -d '{"question":"<the scenario-2 question>"}' | jq '[.citations[].video_id]'
```

**Expect**: zero citations from `$PID` immediately after deletion (SC-010), and the row gone from
the listing.

**Duplicate check**: re-register the same URL for the same tenant → the second item ends `skipped`
with `duplicate of pp_…`, not indexed twice.

---

## Acceptance summary

| Criterion | Scenario |
|---|---|
| SC-001 register < 1s, no fetch | 1 |
| SC-002 reaches searchable, observable throughout | 1 |
| SC-003 ≥ 3 distinct page citations (collapse reproduced first) | 0 + 2 |
| SC-004 100% page accuracy, 0% model-originated | 2 + 7 |
| SC-005 mixed answer, cap respected | 3 |
| SC-006 papers-only does not abstain | 5 |
| SC-007 fair admission within 2 rounds | 6 |
| SC-008 in-flight ceiling never exceeded | 6 |
| SC-009 video-only citations identical | 4 |
| SC-010 delete removes from results | 8 |
| SC-011 every failure mode distinguishable and terminal | 8 |
| SC-012 works with no third-party key | 5 |
