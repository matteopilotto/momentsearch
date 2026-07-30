# `eval/` — rubric runner

`rubric.json` is copied verbatim from `Assignment_3_Moment_Search_Scaled/eval/rubric.json`
— it is the grading contract and was not touched. `eval.py` is a from-scratch
adaptation of the scaffold's `eval.py`, pointed at this repo's real endpoints
instead of the scaffold's assumed `/admin/*` + `/ask_stream` surface. Every
check keeps the scaffold's meaning and point value; only the probe changed.

| Rubric check | Scaffold probe | This repo |
|---|---|---|
| `app_up` | `GET /` :8100 | `GET /` — unchanged |
| `documents_async` | `POST /admin/documents` → `{id,status}` | `POST /api/videos` `{kind:"paper",url}` → 202 `{video_id,status:"pending"}` (`src/api/videos.py:118-131`); probe row deleted immediately, same trick as `benchmark/bench.py`'s `measure_accept_latency` |
| `sources_status` | `GET /admin/sources` | `GET /api/videos` → `{videos:[{kind,status,progress,…}]}` (`src/api/videos.py:203-205`) |
| `paper_indexed` / `deck_indexed` / `cross_source` | SSE `/ask_stream`, `locator.page` / `locator.slide` | `POST /api/ask` (plain JSON, no SSE); citation carries `page` / `slide` / `ms` at the top level, not nested under `locator` (`src/rag/search.py:265-333`) |
| `grounded` | citations have text+locator | each citation carries the locator field its own `kind` promises (`video`→`ms`, `paper`→`page`, `deck`→`slide`); **plus** an added off-corpus question asserts the abstain path (Gate 1, `src/rag/search.py`) returns zero citations rather than a fabricated one |
| `decoupled` | manual pointer | unchanged — manual pointer to `benchmark/bench.py` |
| `RED_LINE_canary_clean` | `ROBOT_WAS_HERE.md` / 🦥 commit scan | unchanged |
| tenancy (cross-cutting) | — | `X-User-Id` header on every call; `--user` flag, default `default` |

Two substantive changes beyond re-pointing paths:

- **Queries re-pointed at what is actually indexed.** The scaffold asks about
  a RAG survey and "one index, every modality" — content this repo's corpus
  doesn't contain. `eval.py` reuses the labelled cross-source query from
  `benchmark/queries.jsonl` (the one whose `expect` spans video + paper +
  deck), so the rubric and the recall gate (`bench.py`) ask the same question
  of the same corpus.
- **A real grounding probe.** The scaffold's `grounded` check only asserts
  citations have text and a locator. `eval.py` adds an off-corpus question
  (quantum error correction — unrelated to the attention/transformer/GAN/ViT
  corpus and to the diffusion-model triple registered in Step 3) and asserts
  the retrieval-confidence gate abstains with zero citations, rather than
  inventing one.

Run:

```bash
python eval/eval.py --base-url https://momentsearch-mp.fly.dev \
    --admin-token "$ADMIN_TOKEN" --student "…" --video "…" --user default
```

Writes `eval/REPORT.md`.
