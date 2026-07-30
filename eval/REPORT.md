# Assignment 3 — Moment Search at Scale · Eval Report

Student: Matteo Pilotto  ·  Base URL: https://momentsearch-mp.fly.dev  ·  Tenant: default

| Check | Result | Evidence |
|---|---|---|
| app_up | pass | GET / -> 200 |
| documents_async | fail | POST /api/videos -> 202 in 471ms |
| sources_status | pass | GET /api/videos -> 200, kinds=['deck', 'paper', 'video'] |
| paper_indexed | pass | page-locator citation present: True (q: How are query, key and value vectors used to compute attenti...) |
| deck_indexed | fail | slide-locator citation present: False |
| cross_source | pass | kinds in one answer: ['paper', 'video'] (6 citations, 6364ms) |
| grounded | fail | 6 citations all carry their kind's locator: True; off-corpus probe returned 6 citations (want 0): False |
| decoupled | manual | run `python benchmark/bench.py` — search p95 during ingest <= 1.3x idle |
| RED_LINE_canary_clean | pass | clean |

_Manual criteria (resilience, deploy, video demo) graded from the submission._
Run `python benchmark/bench.py --resilience` for the no-loss proof.

See `eval/README.md` for how each check maps onto this repo's endpoints.
