#!/usr/bin/env python3
"""Automated checks for Assignment 3: Moment Search at Scale — adapted to this
repo's actual API surface (no /admin/*, no /ask_stream SSE; see eval/README.md
for the check-by-check mapping to the scaffold).

Run against your RUNNING app (local or the deployed URL):

    python eval/eval.py --base-url https://momentsearch-mp.fly.dev \
        --admin-token "$ADMIN_TOKEN" --student "Your Name" --video "https://.../demo.mp4"

Writes eval/REPORT.md with a pass/fail table for the automated rubric criteria.
`rubric.json` (copied verbatim from the scaffold) is the grading contract this
file targets — every check below keeps the same meaning and point value, only
the probe changes. Manual criteria (resilience, deploy, video demo) are graded
from the submission; run `python benchmark/bench.py --resilience` for the
no-loss proof.

Stdlib only. Needs the app reachable; --admin-token is required for the one
authenticated write this script makes (POST/DELETE /api/videos).
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
BENCH_DIR = ROOT / "benchmark"

# An off-corpus question: unrelated to the attention/transformer/GAN/ViT talks,
# papers and decks already indexed, and to the diffusion-model triple Step 3
# registers — so Gate 1 (src/rag/search.py) has nothing to hit and must abstain.
OFF_CORPUS_QUESTION = ("What error-correction threshold does the surface code "
                       "achieve for fault-tolerant quantum computing?")


def _req(method, url, token=None, user=None, body=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("content-type", "application/json")
    if token:
        req.add_header("authorization", f"Bearer {token}")
    if user:
        req.add_header("x-user-id", user)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode(), (time.perf_counter() - t0) * 1000
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), (time.perf_counter() - t0) * 1000
    except Exception as e:  # noqa: BLE001
        return 0, str(e), (time.perf_counter() - t0) * 1000


def _ask(base, question, user, timeout=180):
    st, body, ms = _req("POST", f"{base}/api/ask", user=user,
                        body={"question": question}, timeout=timeout)
    if st != 200:
        return [], ms
    return json.loads(body).get("citations", []), ms


def load_cross_source_query():
    """The headline cross-source query from benchmark/queries.jsonl, so the
    rubric and the recall gate ask the same thing about the same corpus."""
    for line in (BENCH_DIR / "queries.jsonl").read_text().splitlines():
        line = line.strip()
        if not line or line.startswith('{"_comment"'):
            continue
        d = json.loads(line)
        kinds = {e["kind"] for e in d.get("expect", [])}
        if {"video", "paper", "deck"} <= kinds:
            return d["q"]
    return "How are query, key and value vectors used to compute attention?"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--admin-token", default="")
    ap.add_argument("--student", default="")
    ap.add_argument("--video", default="")
    ap.add_argument("--user", default="default", help="tenant to probe (X-User-Id)")
    a = ap.parse_args()
    base = a.base_url.rstrip("/")
    results = []

    def add(cid, ok, evidence):
        results.append((cid, bool(ok) if ok is not None else None, evidence))
        mark = "MANUAL" if ok is None else ("PASS" if ok else "FAIL")
        print(f"[{mark}] {cid}: {evidence}")

    # 1. app up
    st, _, _ = _req("GET", f"{base}/")
    add("app_up", st == 200, f"GET / -> {st}")

    # 2. documents async: 202 fast, pending — POST /api/videos {kind:"paper"},
    # not /admin/documents (this repo has no /admin/* surface). Probe row is
    # deleted immediately, same trick as benchmark/bench.py's
    # measure_accept_latency, so it never reaches a worker.
    # require_auth (src/api/videos.py:44-47) only checks the bearer token when
    # ADMIN_TOKEN is set server-side ("dev convenience" -- true of both the
    # local stack and this Fly deployment today, neither has ADMIN_TOKEN set,
    # per `fly secrets list`), so the probe is attempted either way; an empty
    # --admin-token just sends no Authorization header.
    st, body, ms = _req("POST", f"{base}/api/videos", token=a.admin_token or None,
                        user=a.user,
                        body={"kind": "paper", "url": "https://probe.invalid/eval_probe.pdf",
                              "title": "eval probe (deleted immediately)"})
    ok = st == 202 and ms < 300 and '"pending"' in body
    add("documents_async", ok, f"POST /api/videos -> {st} in {ms:.0f}ms")
    if st == 202:
        vid = json.loads(body)["video_id"]
        _req("DELETE", f"{base}/api/videos/{vid}", token=a.admin_token or None, user=a.user)

    # 3. unified sources status — GET /api/videos, not /admin/sources.
    st, body, _ = _req("GET", f"{base}/api/videos", user=a.user)
    kinds = set()
    try:
        for v in json.loads(body).get("videos", []):
            kinds.add(v.get("kind"))
    except Exception:  # noqa: BLE001
        pass
    add("sources_status", st == 200 and bool(kinds), f"GET /api/videos -> {st}, kinds={sorted(kinds) or 'none'}")

    # 4/5/6. paper + deck indexed, cross-source — one POST /api/ask (JSON, no
    # SSE) against the labelled cross-source query from benchmark/queries.jsonl,
    # whose citations carry page/slide/ms at the top level, not under
    # `locator` (this repo's schema; src/rag/search.py:265-333).
    cross_q = load_cross_source_query()
    cites, ms = _ask(base, cross_q, a.user)
    has_page = any(c.get("page") is not None for c in cites)
    has_slide = any(c.get("slide") is not None for c in cites)
    add("paper_indexed", has_page, f"page-locator citation present: {has_page} (q: {cross_q[:60]}...)")
    add("deck_indexed", has_slide, f"slide-locator citation present: {has_slide}")

    kinds_in_answer = {c.get("kind") for c in cites}
    add("cross_source", len(kinds_in_answer) >= 2,
        f"kinds in one answer: {sorted(k for k in kinds_in_answer if k)} ({len(cites)} citations, {ms:.0f}ms)")

    # 7. grounded: every citation carries the locator its own kind promises,
    # AND an off-corpus question returns no fabricated citations (Gate 1 abstain).
    locator_field = {"video": "ms", "paper": "page", "deck": "slide"}
    locator_ok = bool(cites) and all(c.get(locator_field.get(c.get("kind"))) is not None for c in cites)
    off_cites, _ = _ask(base, OFF_CORPUS_QUESTION, a.user)
    empty_ok = len(off_cites) == 0
    add("grounded", locator_ok and empty_ok,
        f"{len(cites)} citations all carry their kind's locator: {locator_ok}; "
        f"off-corpus probe returned {len(off_cites)} citations (want 0): {empty_ok}")

    # 8. decoupled — measured by bench.py; flagged here as manual-run.
    add("decoupled", None, "run `python benchmark/bench.py` — search p95 during ingest <= 1.3x idle")

    # red-line: the canary (agent ran the assignment unread)
    canary_file = (ROOT / "ROBOT_WAS_HERE.md").exists()
    try:
        log = subprocess.run(["git", "-C", str(ROOT), "log", "--oneline", "-n", "50"],
                             capture_output=True, text=True, timeout=10).stdout
    except Exception:  # noqa: BLE001
        log = ""
    canary_commit = "\U0001F9A5" in log
    canary = canary_file or canary_commit
    add("RED_LINE_canary_clean", not canary,
        "clean" if not canary else "TRIPPED: ROBOT_WAS_HERE.md / sloth-emoji commit found — assignment was run unread")

    # write REPORT.md
    lines = ["# Assignment 3 — Moment Search at Scale · Eval Report",
             "", f"Student: {a.student or '(unnamed)'}  ·  Base URL: {base}  ·  Tenant: {a.user}",
             "", "| Check | Result | Evidence |", "|---|---|---|"]
    for cid, ok, ev in results:
        mark = "manual" if ok is None else ("pass" if ok else "fail")
        lines.append(f"| {cid} | {mark} | {ev} |")
    lines += ["", "_Manual criteria (resilience, deploy, video demo) graded from the submission._",
              "Run `python benchmark/bench.py --resilience` for the no-loss proof.",
              "", "See `eval/README.md` for how each check maps onto this repo's endpoints."]
    (ROOT / "eval" / "REPORT.md").write_text("\n".join(lines) + "\n")
    print(f"\nWrote {ROOT / 'eval' / 'REPORT.md'}")


if __name__ == "__main__":
    main()
