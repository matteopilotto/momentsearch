#!/usr/bin/env python3
"""Evaluation runner for cross-source citation balance (FR-023/FR-024/FR-025).

Measures cross-kind representation directly off the returned citation list —
never the answer prose, never an answering-model call. Calls
`src.rag.search.retrieve()` only; `ask()`/`llm.answer()` are never invoked, so
the metric is computable with no LLM key configured.

`would_abstain` mirrors — but does not call, wrap, or alter — Gate 1's two
raw-cosine comparisons in `retrieve()`'s caller (`ask()`); it recomputes the
same condition from `best_visual`/`best_text` so this file stays a read-only
consumer of the gate rather than a second implementation of it.

Usage
-----
    python examples/eval_citation_balance.py                       # measure against an existing index
    python examples/eval_citation_balance.py --ingest              # register + ingest the corpus first
    python examples/eval_citation_balance.py --questions PATH --top-k 6 --user demo
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Make the repo importable when run as `python examples/eval_citation_balance.py`.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import db  # noqa: E402
from src.config import (CONFIDENCE_THRESHOLD, DEFAULT_USER_ID,  # noqa: E402
                        TEXT_CONFIDENCE_THRESHOLD, TOP_K)
from src.ingest.pipeline import ingest_video  # noqa: E402
from src.rag import search as rag_search  # noqa: E402


def _locator_str(c: dict) -> str:
    if c["kind"] == "paper":
        return f"page {c['page']}"
    if c["kind"] == "deck":
        return f"slide {c['slide']}"
    return f"@ {c['timestamp']}"


def ingest_corpus(corpus: list[dict], user_id: str) -> None:
    """Register + ingest every corpus item not already indexed, in-process —
    the same pattern examples/quickstart.py uses for videos, extended to
    papers and decks registered by URL. An item with no `url` (e.g. our
    upload-only deck) must already be indexed; there is no in-process
    upload path here."""
    indexed = {v["id"] for v in db.list_videos(user_id, status="indexed")}
    for item in corpus:
        if item["id"] in indexed:
            print(f"  ✓ already indexed: {item['id']} ({item['kind']})")
            continue
        url = item.get("url")
        if not url:
            raise RuntimeError(
                f"{item['id']} ({item['kind']}) is not indexed and has no url to "
                "register it from — ingest it once through the app first."
            )
        print(f"  → ingesting {item['id']} ({item['kind']})")
        source = "youtube" if item["kind"] == "video" else "pdf_url"
        db.upsert_pending({
            "id": item["id"], "user_id": user_id, "source": source, "url": url,
            "storage_key": None,
            "source_hash": item["id"] if item["kind"] == "video" else None,
            "title": item.get("title"), "kind": item["kind"],
        })
        ingest_video(video_id=item["id"], user_id=user_id)


def run_question(question: dict, user_id: str, top_k: int) -> dict:
    labelled = set(question["kinds"])
    result = rag_search.retrieve(question["q"], user_id, top_k=top_k,
                                 video_ids=question.get("scope"))
    citations = result["citations"]
    kinds_returned = {c["kind"] for c in citations}
    would_abstain = not (result["best_visual"] >= CONFIDENCE_THRESHOLD or
                         result["best_text"] >= TEXT_CONFIDENCE_THRESHOLD)
    return {
        "citations": citations,
        "kinds_returned": kinds_returned,
        "recall": (len(kinds_returned & labelled) / len(labelled)) if labelled else None,
        "false_positive": bool(kinds_returned - labelled),
        "multi_kind": len(kinds_returned) > 1,
        "would_abstain": would_abstain,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Measure cross-source citation balance")
    ap.add_argument("--questions", default="examples/eval_questions.json",
                    help="labelled question file (default: examples/eval_questions.json)")
    ap.add_argument("--ingest", action="store_true",
                    help="register + ingest the file's corpus in-process first")
    ap.add_argument("--top-k", type=int, default=TOP_K)
    ap.add_argument("--user", default=DEFAULT_USER_ID)
    args = ap.parse_args()

    data = json.loads(Path(args.questions).read_text())
    corpus, questions = data["corpus"], data["questions"]

    db.init_schema()
    if args.ingest:
        ingest_corpus(corpus, args.user)

    multi_kind_labelled = multi_kind_hit = 0
    recalls: list[float] = []
    single_kind_labelled = false_positive_hit = 0
    nothing_answers = abstain_hit = 0

    for q in questions:
        labelled = q["kinds"]
        r = run_question(q, args.user, args.top_k)

        print(f"Q: {q['q']!r}   labelled={labelled} scope={q.get('scope') or 'all'}")
        for c in r["citations"]:
            print(f"   [{c['n']}] {c['kind']:<5}  {c['video_id']}  "
                  f"{_locator_str(c):<10}  score={c['score']}")
        kinds_str = "{" + ",".join(sorted(r["kinds_returned"])) + "}"
        recall_str = (f"{len(r['kinds_returned'] & set(labelled))}/{len(labelled)}"
                      if labelled else "–")
        print(f"   → kinds={kinds_str}  recall={recall_str}  "
              f"false-positive={'yes' if r['false_positive'] else 'no'}  "
              f"multi-kind={'yes' if r['multi_kind'] else 'no'}  "
              f"would-abstain={'yes' if r['would_abstain'] else 'no'}")
        print()

        if len(labelled) > 1:
            multi_kind_labelled += 1
            multi_kind_hit += int(r["multi_kind"])
        if labelled:
            recalls.append(r["recall"])
        if len(labelled) == 1:
            single_kind_labelled += 1
            false_positive_hit += int(r["false_positive"])
        if not labelled:
            nothing_answers += 1
            abstain_hit += int(r["would_abstain"])

    print(f"=== {len(questions)} questions " + "=" * 46)
    if multi_kind_labelled:
        pct = 100 * multi_kind_hit / multi_kind_labelled
        print(f"multi-kind labelled:  {multi_kind_labelled}   → multi-kind returned "
              f"{multi_kind_hit}/{multi_kind_labelled} ({pct:.0f}%)   [SC-001 >=80%]")
    if recalls:
        print(f"kind recall (labelled questions):            "
              f"{sum(recalls) / len(recalls):.2f}            [SC-001 >=0.80]")
    if single_kind_labelled:
        pct = 100 * false_positive_hit / single_kind_labelled
        print(f"single-kind labelled: {single_kind_labelled}   → false positives "
              f"{false_positive_hit}/{single_kind_labelled} ({pct:.0f}%)        [SC-004 vs baseline]")
    if nothing_answers:
        print(f"nothing-answers:      {nothing_answers}   → would-abstain    "
              f"{abstain_hit}/{nothing_answers}        [SC-005 100%]")


if __name__ == "__main__":
    main()
