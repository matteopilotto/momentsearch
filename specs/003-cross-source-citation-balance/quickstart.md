# Quickstart: Validating Cross-Source Citation Balance

**Feature**: 003-cross-source-citation-balance | **Plan**: [plan.md](./plan.md) |
**Contracts**: [ranking-contract.md](./contracts/ranking-contract.md),
[eval-runner.md](./contracts/eval-runner.md)

A runnable validation walkthrough. This repo has no test suite; per the constitution's Quality
Gates, a read-path change is verified by **an actual run with the observed result recorded**. Every
scenario below maps to success criteria in [spec.md](./spec.md).

> **Scenario 0 must be run BEFORE any code changes.** SC-003 and SC-004 are *before/after*
> comparisons — without the baseline captured on `main` they are unfalsifiable.

---

## Prerequisites

```bash
cp .env.example .env          # DATABASE_URL + QDRANT_URL are what matter here
pip install -r requirements.txt
docker run -p 6333:6333 qdrant/qdrant      # or point QDRANT_URL at a hosted instance
```

No LLM key is required for scenarios 0–3 and 6–7 (that is the point of Principle III). Scenarios 4–5
need one to inspect synthesized prose.

**Corpus**: one conference talk, the paper it is based on, and the slide deck presented alongside
it, plus two unrelated items. Register them through the existing paths (`POST /api/videos` with
`kind` `video` / `paper` / `deck`), or let the runner do it:

```bash
python examples/eval_citation_balance.py --ingest      # builds the corpus, then measures
```

---

## Scenario 0 — Capture the pre-change baseline (run on `main`) → SC-003, SC-004

```bash
git switch main
python examples/eval_citation_balance.py > /tmp/baseline.txt      # after the corpus is indexed
```

**Expected**: near-zero multi-kind lists — most questions return only `video` citations. Record the
file; it is the reference for scenarios 3 and 6.

> If the runner does not exist yet on `main`, run it from the feature branch with `git stash` on the
> `src/` changes, or check out `examples/` from the branch onto `main` — the runner only *reads* the
> read path.

**Verify**: `/tmp/baseline.txt` exists and its tally line shows a low multi-kind rate. Paste the
tally into the implementation notes.

---

## Scenario 1 — A mixed corpus answers from more than one kind → SC-001, US1

```bash
python examples/eval_citation_balance.py
```

**Expected**:

- For questions labelled with more than one kind, **≥80%** of citation lists contain more than one
  kind, and kind recall is **≥0.80**.
- Each citation carries its own locator: `@ MM:SS` for the talk, `page N` for the paper,
  `slide N` for the deck.

**Verify**: the tally's first two lines meet their bracketed targets. Then spot-check one question in
the UI (`http://localhost:8000`) — the paper citation deeplinks to `…#page=N`, the deck citation
shows a slide thumbnail and opens the PDF at that slide, the video citation seeks to its timestamp.

---

## Scenario 2 — Identical content, three kinds, adjacent ranks → SC-002, US2

Ask a question about content that appears in all three items:

```bash
python examples/eval_citation_balance.py --questions examples/eval_questions.json | grep -A6 'the same claim'
```

**Expected**: all three kinds present, at ranks **no more than two positions apart**. By construction
they land on the same adjusted score (each is top-ranked on every branch its kind reaches), so the
tie-break orders them by item id — deterministically, the same way on every run.

**Verify**: run it twice; the two outputs are identical (B6 in the ranking contract).

---

## Scenario 3 — Single-kind corpus is byte-identical → SC-003, US3

The question file's `scope`d questions restrict retrieval to the talk alone, giving a single-kind
corpus without a second index:

```bash
python examples/eval_citation_balance.py | grep 'scope='  > /tmp/after-scoped.txt
grep 'scope=' /tmp/baseline.txt > /tmp/before-scoped.txt
diff /tmp/before-scoped.txt /tmp/after-scoped.txt
```

**Expected**: **empty diff** — same citations, same order, same `score` values. A single kind gets a
single scalar divisor, and `score` still reports the unadjusted fused value.

**Verify**: `diff` exits 0. Record that in the implementation notes; this is the strongest evidence
for FR-003/FR-007.

---

## Scenario 4 — No padding → SC-004, US3

**Expected**: on the questions labelled as answerable by exactly one kind, the false-positive rate is
**no higher than** the same line in `/tmp/baseline.txt`.

```bash
grep 'false positives' /tmp/baseline.txt /tmp/after.txt
```

**Verify**: the after-value ≤ the before-value. If it increased, the accepted cost recorded in
[research.md R-001](./research.md) has materialized and the plan's fallback applies (see plan.md,
"Risk and fallback") — do not paper over it.

---

## Scenario 5 — Abstain is untouched → SC-005, US3

The question file contains a question no indexed source answers.

**Expected**: `would-abstain=yes`, and via the API the answer is the abstain sentence with
`abstained: true`, `llm_used: false`.

```bash
curl -s -X POST localhost:8000/api/ask -H 'X-User-Id: demo' -H 'content-type: application/json' \
  -d '{"question":"what is the melting point of gallium"}' | python -m json.tool
```

**Verify**: `llm_used` is `false` (zero model calls), and the message says **sources**, not videos
(FR-012/SC-009).

---

## Scenario 6 — The benefit lands on a pre-change index → SC-006

Run scenario 1 **without** `--ingest`, against the index built for scenario 0.

**Expected**: the improvement appears with zero items re-ingested and zero vectors recomputed —
nothing the mechanism reads is stored.

**Verify**: `SELECT status, updated_at FROM ms_videos` shows no row touched since scenario 0, and
Qdrant point counts are unchanged.

---

## Scenario 7 — Keyless retrieval and the no-model fallback → SC-007, FR-014

```bash
LLM_API_KEY= LLM_MODEL= python examples/quickstart.py --skip-ingest --ask "how is attention computed"
```

**Expected**: ranked results, each named by its own locator ("page 7", "slide 14", "01:24"), with
kind-neutral wording and the retrieval-only note. No key, no failure.

---

## Scenario 8 — Mixed evidence reads as one argument → SC-008, SC-009, US4

With a model configured, ask a question answered by several kinds through `/api/ask` and read the
prose.

**Expected**: citations from different kinds that support the **same** claim appear together on one
claim (`[1, 3]`), not split into separate paragraphs by kind; genuinely different points stay in
separate paragraphs. No sentence in the answer path calls the corpus "your videos".

**Verify**: at least 80% of the labelled multi-kind questions read this way. Also `grep -rn "video"`
over the four wording sites listed in [research.md R-006](./research.md) — none of them names videos
as the thing searched.

---

## Scenario 9 — Latency → SC-010

**Expected**: no measurable increase. Rebalancing is O(windows ≤ 40) of dict arithmetic with no
extra retrieval and no model call.

```bash
for i in 1 2 3; do curl -s -o /dev/null -w '%{time_total}\n' -X POST localhost:8000/api/ask \
  -H 'X-User-Id: demo' -H 'content-type: application/json' -d '{"question":"…"}'; done
```

**Verify**: median within noise of the same three calls on `main`.

---

## Constitution quality gate

Independent of the scenarios above, the change is not done until:

```bash
python -m py_compile src/**/*.py     # passes
uvicorn src.app:app --port 8000      # app boots
python examples/eval_citation_balance.py   # actual run, observed result recorded
```

The third item is the retrieval-change requirement from the constitution's Quality Gates: the run
must be *performed* and its output *reported*, not asserted.
