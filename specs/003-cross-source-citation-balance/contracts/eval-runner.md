# Contract: Evaluation Runner

**Feature**: 003-cross-source-citation-balance | **Surface**:
`examples/eval_citation_balance.py` + `examples/eval_questions.json`

The one new interface this feature adds: a committed, reproducible way to *measure* cross-source
representation instead of eyeballing it (FR-023/FR-024/FR-025). It is an example script, not a test
framework, not a CI job, and it introduces no configuration.

---

## CLI

```bash
python examples/eval_citation_balance.py [--questions PATH] [--ingest] [--top-k N] [--user USER_ID]
```

| Flag | Default | Meaning |
|---|---|---|
| `--questions` | `examples/eval_questions.json` | The labelled question file |
| `--ingest` | off | Register + ingest the file's `corpus` in-process first (as `examples/quickstart.py` does). Omit it to measure against an index built **before** this change — the SC-006 run |
| `--top-k` | `TOP_K` (6) | Citation budget, passed straight to `retrieve()` |
| `--user` | `DEFAULT_USER_ID` | Tenant to query |

Exit status is `0` whenever the run completes; the runner **reports**, it does not gate
(constitution → Quality Gates: this repo has no automated gate).

## Behavioural contract

| # | Guarantee | Requirement |
|---|---|---|
| E1 | Calls `search.retrieve()` only — **never** `search.ask()` and never `llm.answer()`. Zero answering-model calls in any code path, whether or not a model is configured. | FR-023 |
| E2 | The metric is computed from the returned citation list, never from answer prose. | FR-023 |
| E3 | Output is deterministic for an unchanged index: same lines, same order, so two runs can be `diff`ed. | FR-004, SC-003 |
| E4 | Reads only the labelled file and the existing index. Writes no file, mutates no row, adds no config, adds no dependency (stdlib `json` + `argparse`). | FR-025 |
| E5 | Abstention is reported by mirroring Gate 1's two comparisons on the `best_visual` / `best_text` values `retrieve()` already returns. It does not re-implement, wrap, or alter the gate. | FR-024, D-004 |

## Output format

Per question — one header line, one line per citation, one summary line:

```text
Q: "how does the model handle long context?"   labelled=[video,paper,deck] scope=all
   [1] video  yt_dQw4  @ 12:41   score=0.0462
   [2] paper  pp_a17f  page 7    score=0.0159
   [3] deck   dk_9c02  slide 14  score=0.0311
   → kinds={deck,paper,video}  recall=3/3  false-positive=no  multi-kind=yes  would-abstain=no
```

Then a final tally:

```text
=== 12 questions =====================================================
multi-kind labelled:  8   → multi-kind returned 7/8 (88%)   [SC-001 ≥80%]
kind recall (labelled questions):            0.86            [SC-001 ≥0.80]
single-kind labelled: 3   → false positives 1/3 (33%)        [SC-004 vs baseline]
nothing-answers:      1   → would-abstain    1/1             [SC-005 100%]
```

The bracketed target names the success criterion each number serves, so a run is self-explaining.
For SC-004 the number is compared against the same run on `main` — the runner prints it, the
operator compares it (E3 makes that a `diff`).

## Question file

Schema and required coverage: [data-model.md §6](../data-model.md). Summary — a `corpus` list of
manifest ids/URLs/kinds, and a `questions` list of `{q, kinds, scope?, note?}` where `kinds` is the
label of source kinds that genuinely answer the question and `[]` marks the nothing-answers case.
