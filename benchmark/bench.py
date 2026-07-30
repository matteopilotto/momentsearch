#!/usr/bin/env python3
"""Benchmark + SLA gate for MomentSearch's ingestion queue.

    python benchmark/bench.py                 # accept-latency, ingest-vs-search, recall, throughput
    python benchmark/bench.py --resilience    # kill a worker mid-ingest, assert no loss
    python benchmark/bench.py --json out.json # also write machine-readable results

Exits non-zero if ANY target in sla.json is missed, so it doubles as a grading
gate and a CI check.

What it measures, and why each number means something:

  accept latency      POST /api/videos must insert a `pending` row, schedule
                      queue work and return 202 — never parse in the request.
                      Probe rows are deleted again as soon as they're timed.
  ingest vs. search   the SAME question set is timed twice: once against an
                      idle system, once while a real backfill drains through
                      the workers. The ratio is the decoupling proof.
  recall@10           labelled queries (benchmark/queries.jsonl) resolved
                      against the live manifest, scored on the citations
                      /api/ask actually returns.
  throughput          chunks (frame_count) indexed by the backfill / wall clock.

Two tenants are used, exactly as production would: the backfill lands in the
BENCH tenant (`--bench-user`, purged before every run so nothing dedup-skips),
while search is measured against the corpus tenant (`--search-user`) that a
real user is querying. Ingestion and search therefore never share a tenant,
only the workers, the API and the index — which is precisely what the SLA is
about.

Env: BASE_URL (default http://localhost:8000), ADMIN_TOKEN (sent when set).
Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import shlex
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parent.parent
BENCH_DIR = ROOT / "benchmark"
SLA = json.loads((BENCH_DIR / "sla.json").read_text())
BASE = os.getenv("BASE_URL", "http://localhost:8000").rstrip("/")
ADMIN = os.getenv("ADMIN_TOKEN", "")

# src/config.py's lifecycle, as seen from outside the process.
TERMINAL = ("indexed", "skipped", "failed")
WORKING = ("queued", "fetching", "sampling", "embedding")

# Every metered request feeds the error-rate gate.
_calls = {"n": 0, "err": 0}


# ── HTTP ──────────────────────────────────────────────────────────────────────

def _req(method, path, body=None, user=None, timeout=180, meter=False):
    url = f"{BASE}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("content-type", "application/json")
    if ADMIN:
        req.add_header("authorization", f"Bearer {ADMIN}")
    if user:
        req.add_header("x-user-id", user)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            st, text = r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        st, text = e.code, e.read().decode()
    except Exception as e:  # noqa: BLE001 — a transport failure is an error, not a crash
        st, text = 0, str(e)
    ms = (time.perf_counter() - t0) * 1000
    if meter:
        _calls["n"] += 1
        if not 200 <= st < 300:
            _calls["err"] += 1
    return st, text, ms


def p95(xs):
    return statistics.quantiles(xs, n=100)[94] if len(xs) >= 20 else (max(xs) if xs else 0.0)


def p50(xs):
    return statistics.median(xs) if xs else 0.0


# ── Manifest helpers (GET /api/videos is this repo's unified source status) ────

def sources(user):
    st, body, _ = _req("GET", "/api/videos", user=user, timeout=30)
    if st != 200:
        sys.exit(f"GET /api/videos -> {st}: {body[:300]}\nIs the app running at {BASE}?")
    return json.loads(body)["videos"]


def by_id(user, ids):
    return {r["id"]: r for r in sources(user) if r["id"] in set(ids)}


def register(kind, url, title, user, meter=False):
    return _req("POST", "/api/videos", body={"kind": kind, "url": url, "title": title},
                user=user, timeout=30, meter=meter)


def purge(user, search_user):
    """Empty the bench tenant so every run re-ingests from scratch instead of
    being dedup-skipped by its own previous run."""
    if user == search_user:
        sys.exit(f"refusing to purge {user!r}: it is the tenant being searched. "
                 "Pick a --bench-user that owns nothing you care about.")
    rows = sources(user)
    for r in rows:
        _req("DELETE", f"/api/videos/{r['id']}", user=user, timeout=60)
    if rows:
        print(f"  purged {len(rows)} row(s) from tenant {user!r}")
    return len(rows)


def _fingerprint(rows):
    """A comparable snapshot of manifest liveness — any real progress (a stage
    advancing, a heartbeat, an attempts bump) changes this."""
    return tuple(sorted(
        (i, r.get("status"), r.get("progress"), r.get("frame_count"),
         r.get("attempts"), r.get("updated_at"))
        for i, r in rows.items()))


def poll_until(user, ids, predicate, timeout, label, stall_seconds=None):
    """Poll the manifest until `predicate(rows_by_id)` holds, or nothing about
    the rows (status/progress/frame_count/attempts/updated_at) changes for
    `stall_seconds` — whichever comes first, bounded by `timeout` as a hard
    backstop. A fixed timeout means every "nothing is happening" case waits
    the full window; stall detection concludes as soon as the manifest goes
    quiet, which is what actually signals "done" or "stuck". Returns
    (rows_by_id, satisfied, stalled)."""
    deadline = time.time() + timeout
    rows, fp, last_change = {}, None, time.time()
    while time.time() < deadline:
        rows = by_id(user, ids)
        if predicate(rows):
            return rows, True, False
        now_fp = _fingerprint(rows)
        now = time.time()
        if now_fp != fp:
            fp, last_change = now_fp, now
        elif stall_seconds and now - last_change >= stall_seconds:
            print(f"  ! stalled {stall_seconds}s (nothing changed) waiting for {label}")
            return rows, False, True
        time.sleep(2)
    print(f"  ! timed out after {timeout}s waiting for {label}")
    return rows, False, False


def status_counts(rows):
    counts = {}
    for r in rows.values():
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none"


# ── Queries ───────────────────────────────────────────────────────────────────

def load_queries():
    out = []
    for line in (BENCH_DIR / "queries.jsonl").read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        d = json.loads(line)
        if "q" in d:      # the leading `_comment` line documents the schema
            out.append(d)
    return out


def resolve_expected(expect, rows):
    """Map each labelled expectation onto an indexed source id in the tenant.
    Ids are never hard-coded: a paper's/deck's id is a uuid minted at
    registration, so labels match on kind + a url/title substring instead."""
    ids, problems = [], []
    for e in expect:
        needle = e["match"].lower()
        hits = [r for r in rows
                if r["kind"] == e["kind"] and r["status"] == "indexed"
                and needle in f"{r.get('url') or ''} {r.get('title') or ''}".lower()]
        if len(hits) == 1:
            ids.append(hits[0]["id"])
        else:
            problems.append(f"{e['kind']}:{e['match']} matched {len(hits)} indexed sources")
    return ids, problems


def ask(question, user, top_k=None):
    body = {"question": question}
    if top_k:
        body["top_k"] = top_k
    return _req("POST", "/api/ask", body=body, user=user, timeout=180, meter=True)


# ── Measurements ──────────────────────────────────────────────────────────────

def measure_accept_latency(user, n):
    """POST /api/videos must enqueue-and-return. The probe URLs are never
    fetched: each row is deleted again within a second or two, well inside the
    dispatcher's tick, so nothing is left behind for a worker to fail on."""
    lat, ids = [], []
    for i in range(n):
        st, body, ms = register("paper", f"https://probe.invalid/accept_{i}.pdf",
                                f"accept probe {i}", user, meter=True)
        if st != 202:
            print(f"  ! probe {i}: POST /api/videos -> {st} {body[:120]}")
            continue
        lat.append(ms)
        ids.append(json.loads(body)["video_id"])
    for vid in ids:
        _req("DELETE", f"/api/videos/{vid}", user=user, timeout=30)
    print(f"  {len(lat)}/{n} probes accepted (202), p50 {p50(lat):.0f}ms, rows cleaned up")
    # Accept latency is one manifest INSERT plus the framework. Time the two
    # ends of that — a DB-free endpoint and a single-query one — so a failure
    # says which half owns it instead of just "too slow". A remote Postgres
    # can blow this gate on its own while the property the gate protects (no
    # parsing in the request path) is perfectly intact.
    nodb = [_req("GET", "/api/health", timeout=30)[2] for _ in range(5)]
    onedb = [_req("GET", "/api/videos", user=user, timeout=30)[2] for _ in range(5)]
    print(f"  baseline: /api/health (no DB) p50 {p50(nodb):.0f}ms · "
          f"/api/videos (1 manifest query) p50 {p50(onedb):.0f}ms")
    return p95(lat) if lat else float("inf")


def measure_search(questions, user, n, top_k, clients=4):
    """Fire `n` searches across `clients` concurrent workers — models users
    actually searching during a backfill (serialized single-client timing
    would just measure one worst-case LLM call, not contention)."""
    def _one(i):
        st, _, ms = ask(questions[i % len(questions)], user, top_k=top_k)
        return ms if st == 200 else None

    with ThreadPoolExecutor(max_workers=clients) as ex:
        return [ms for ms in ex.map(_one, range(n)) if ms is not None]


def measure_recall(queries, user, top_k):
    """recall@k over the labelled set: per query, the share of its expected
    sources that appear in the citations /api/ask returned. Queries whose
    labels don't resolve to exactly one indexed source each are excluded and
    reported — a missing corpus must not masquerade as bad retrieval."""
    rows = sources(user)
    scored, skipped, bad_locators = [], [], 0
    for q in queries:
        expected, problems = resolve_expected(q["expect"], rows)
        if problems:
            skipped.append((q["q"], problems))
            continue
        st, body, _ = ask(q["q"], user, top_k=top_k)
        if st != 200:
            skipped.append((q["q"], [f"/api/ask -> {st}"]))
            continue
        citations = json.loads(body).get("citations", [])
        got = {c["video_id"] for c in citations}
        for c in citations:
            # Grounding: a citation must carry the locator its kind promises.
            locator = {"video": "ms", "paper": "page", "deck": "slide"}.get(c["kind"])
            if locator is None or c.get(locator) is None:
                bad_locators += 1
        hit = len(got & set(expected))
        scored.append(hit / len(expected))
        kinds = "".join(sorted({c["kind"][0] for c in citations})) or "-"
        print(f"  {hit}/{len(expected)}  [{kinds}] {q['q'][:64]}")
    for q, problems in skipped:
        print(f"  skipped: {q[:64]} — {'; '.join(problems)}")
    if bad_locators:
        print(f"  ! {bad_locators} citation(s) missing the locator their kind promises")
    return (sum(scored) / len(scored) if scored else 0.0), len(scored), len(skipped), bad_locators


# ── Runs ──────────────────────────────────────────────────────────────────────

def start_backfill(user, search_user):
    corpus = json.loads((BENCH_DIR / "corpus.json").read_text())["sources"]
    purge(user, search_user)
    ids, t0 = [], time.perf_counter()
    for s in corpus:
        st, body, _ = register(s["kind"], s["url"], s.get("title"), user, meter=True)
        if st != 202:
            sys.exit(f"backfill register -> {st}: {body[:300]}")
        ids.append(json.loads(body)["video_id"])
    print(f"  registered {len(ids)} source(s) to tenant {user!r}")
    return ids, t0


def main_run(args):
    results, failures = {}, []

    def gate(name, value, ok, target):
        results[name] = {"value": value, "target": target, "pass": bool(ok)}
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {value} (target {target})")
        if not ok:
            failures.append(name)

    queries = load_queries()
    questions = [q["q"] for q in queries]

    print("\n== 1. accept latency (POST /api/videos returns before any parsing) ==")
    accept = measure_accept_latency(args.bench_user, args.accept_n)

    print("\n== 2a. search p95, idle ==")
    idle = measure_search(questions, args.search_user, args.search_n, args.top_k,
                          clients=args.search_clients)
    print(f"  {len(idle)}/{args.search_n} searches ok — p50 {p50(idle):.0f}ms, p95 {p95(idle):.0f}ms")

    print("\n== 2b. search p95 while a backfill drains the queue ==")
    ids, t0 = start_backfill(args.bench_user, args.search_user)
    rows, busy, _ = poll_until(args.bench_user, ids,
                               lambda r: any(x["status"] in WORKING for x in r.values())
                               or all(x["status"] in TERMINAL for x in r.values()),
                               args.warmup_timeout, "the backfill to reach a worker",
                               stall_seconds=args.stall_seconds)
    if not busy:
        print("  ! no source ever left 'pending' — is a worker serving the deployment?")
    during = measure_search(questions, args.search_user, args.search_n, args.top_k,
                            clients=args.search_clients)
    still_busy = any(r["status"] in WORKING for r in by_id(args.bench_user, ids).values())
    print(f"  {len(during)}/{args.search_n} searches ok — p50 {p50(during):.0f}ms, "
          f"p95 {p95(during):.0f}ms  (backfill {status_counts(by_id(args.bench_user, ids))})")
    if not still_busy:
        print("  ! the backfill drained before the search window closed — the ratio "
              "below understates contention; enlarge benchmark/corpus.json")

    print("\n== 3. ingestion throughput ==")
    rows, done, _ = poll_until(args.bench_user, ids,
                               lambda r: r and all(x["status"] in TERMINAL for x in r.values()),
                               args.timeout, "the backfill to finish",
                               stall_seconds=args.stall_seconds)
    elapsed = time.perf_counter() - t0
    chunks = sum(r.get("frame_count") or 0 for r in rows.values() if r["status"] == "indexed")
    throughput = chunks / elapsed if elapsed else 0.0
    print(f"  {chunks} chunks across {len(rows)} source(s) in {elapsed:.0f}s "
          f"({status_counts(rows)})")
    if not done:
        print("  ! the backfill never finished — throughput below is a lower bound")

    print("\n== 4. cross-source recall@10 ==")
    recall, n_scored, n_skipped, bad_locators = measure_recall(queries, args.search_user,
                                                              args.recall_k)

    print()
    ratio = (p95(during) / p95(idle)) if idle and p95(idle) else float("inf")
    err_pct = 100.0 * _calls["err"] / _calls["n"] if _calls["n"] else 0.0
    gate("accept_latency_p95_ms", round(accept, 1),
         accept <= SLA["accept_latency_p95_ms"], SLA["accept_latency_p95_ms"])
    gate("search_p95_during_ingest_ratio", round(ratio, 2),
         ratio <= SLA["search_p95_during_ingest_ratio_max"],
         SLA["search_p95_during_ingest_ratio_max"])
    gate("recall_at_10", round(recall, 3), recall >= SLA["recall_at_10_min"],
         SLA["recall_at_10_min"])
    gate("ingest_throughput_chunks_per_s", round(throughput, 2),
         throughput >= SLA["ingest_throughput_min_chunks_per_s"],
         SLA["ingest_throughput_min_chunks_per_s"])
    gate("error_rate_pct", round(err_pct, 2), err_pct <= SLA["error_rate_max_pct"],
         SLA["error_rate_max_pct"])

    results["detail"] = {
        "search_idle_p50_ms": round(p50(idle), 1), "search_idle_p95_ms": round(p95(idle), 1),
        "search_ingest_p50_ms": round(p50(during), 1), "search_ingest_p95_ms": round(p95(during), 1),
        "backfill_sources": len(ids), "backfill_chunks": chunks,
        "backfill_seconds": round(elapsed, 1), "backfill_finished": done,
        "backfill_still_running_during_search": still_busy,
        "recall_queries_scored": n_scored, "recall_queries_skipped": n_skipped,
        "citations_missing_locator": bad_locators,
        "requests": _calls["n"], "request_errors": _calls["err"],
    }
    return results, failures


def resilience_run(args):
    """Kill a worker mid-ingest and assert the queue lost nothing.

    Asserted from outside the worker, which is all an external harness can
    honestly see: no manifest row disappears, every source reaches a terminal
    state after the restart, none ends 'failed', and no source that was
    already `indexed` when the worker died is ingested a second time (its
    `attempts` counter would have moved). Per-task resume inside a single
    Prefect run is the orchestrator's job and is visible in its run view.
    """
    results, failures = {}, []

    def gate(name, value, ok, target):
        results[name] = {"value": value, "target": target, "pass": bool(ok)}
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {value} (target {target})")
        if not ok:
            failures.append(name)

    print("\n== resilience: no loss when a worker is killed mid-ingest ==")
    ids, _ = start_backfill(args.bench_user, args.search_user)

    # Mid-stream = at least one source finished and at least one is still being
    # worked on, so the kill lands on real in-flight work rather than an idle
    # queue or an already-drained one.
    pre, midstream, _ = poll_until(
        args.bench_user, ids,
        lambda r: any(x["status"] == "indexed" for x in r.values())
        and any(x["status"] in WORKING for x in r.values()),
        args.warmup_timeout, "the backfill to reach mid-stream",
        stall_seconds=args.stall_seconds)
    if not midstream:
        sys.exit(f"never reached mid-stream ({status_counts(pre)}) — nothing to prove. "
                 "Is a worker serving the deployment? Enlarge the corpus if it drained too fast.")
    print(f"  mid-stream: {status_counts(pre)}")

    print(f"  $ {args.kill_cmd}")
    subprocess.run(shlex.split(args.kill_cmd), cwd=ROOT, check=False)
    time.sleep(args.down_seconds)
    print(f"  $ {args.restart_cmd}")
    subprocess.run(shlex.split(args.restart_cmd), cwd=ROOT, check=False)
    t_restart = time.perf_counter()

    # No fixed timeout to "conclude" a stall: the lease (args.lease_seconds)
    # plus a grace window (args.stall_seconds) IS the expected worst-case
    # recovery time, so stall detection turns a 30-minute backstop into a
    # verdict as soon as the manifest goes quiet.
    post, done, stalled = poll_until(args.bench_user, ids,
                                     lambda r: r and all(x["status"] in TERMINAL for x in r.values()),
                                     args.timeout, "every source to reach a terminal state",
                                     stall_seconds=args.stall_seconds)
    recovery_seconds = time.perf_counter() - t_restart
    print(f"  recovery: {recovery_seconds:.0f}s from restart to "
          f"{'every source terminal' if done else ('stalled' if stalled else 'timeout')}")

    dropped = [i for i in ids if i not in post]
    stuck = sorted(i for i, r in post.items() if r["status"] not in TERMINAL)
    failed = sorted(i for i, r in post.items() if r["status"] == "failed")
    rerun = sorted(i for i, r in post.items()
                   if pre.get(i, {}).get("status") == "indexed"
                   and r.get("attempts") != pre[i].get("attempts"))

    print("\n  source                before kill      after restart    attempts")
    for i in ids:
        b, a = pre.get(i, {}), post.get(i, {})
        print(f"  {i:<20}  {b.get('status', '-'):<15}  {a.get('status', 'MISSING'):<15}  "
              f"{b.get('attempts', '-')} -> {a.get('attempts', '-')}")
    print()

    for name, bad, target in (("sources_dropped", dropped, "0 rows lost"),
                              ("sources_stuck", stuck, "0 non-terminal"),
                              ("sources_failed", failed, "0 failed"),
                              ("finished_work_rerun", rerun, "0 re-ingested")):
        gate(name, len(bad) if not bad else f"{len(bad)}: {bad}", not bad, target)
    no_loss = not failures
    gate("no_loss_under_crash", no_loss, no_loss and SLA["no_loss_required"],
         "0 dropped, all indexed")
    results["detail"] = {"before": {i: pre.get(i, {}).get("status") for i in ids},
                         "after": {i: post.get(i, {}).get("status") for i in ids},
                         "reached_terminal": done, "stalled": stalled,
                         "recovery_seconds": round(recovery_seconds, 1)}
    return results, failures


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--resilience", action="store_true",
                    help="crash a worker mid-ingest and assert no loss")
    ap.add_argument("--accept-only", action="store_true",
                    help="run only measure_accept_latency and exit (e.g. to time "
                         "accept latency on a deployed API without the full gate)")
    ap.add_argument("--json", dest="json_out", default="", help="write results as JSON")
    ap.add_argument("--bench-user", default=os.getenv("BENCH_USER_ID", "bench"),
                    help="tenant the backfill is registered to (PURGED before every run)")
    ap.add_argument("--search-user", default=os.getenv("DEFAULT_USER_ID", "default"),
                    help="tenant whose indexed corpus search and recall are measured against")
    ap.add_argument("--accept-n", type=int, default=30, help="accept-latency probes")
    ap.add_argument("--search-n", type=int, default=40,
                    help="searches per phase (idle and during-ingest)")
    ap.add_argument("--search-clients", type=int, default=4,
                    help="concurrent search workers — models real users searching at once")
    ap.add_argument("--top-k", type=int, default=0, help="top_k for the latency probes (0 = server default)")
    ap.add_argument("--recall-k", type=int, default=10, help="k for recall@k")
    ap.add_argument("--timeout", type=int, default=1800, help="hard backstop, seconds, for any wait")
    ap.add_argument("--warmup-timeout", type=int, default=300,
                    help="seconds to wait for the backfill to reach a worker")
    ap.add_argument("--lease-seconds", type=int,
                    default=int(os.getenv("INGEST_LEASE_SECONDS", "300")),
                    help="must match the workers' INGEST_LEASE_SECONDS — used to size "
                         "--stall-seconds so the harness doesn't declare a stall during "
                         "the window the crash-recovery lease is waiting out")
    ap.add_argument("--stall-seconds", type=int, default=0,
                    help="declare a wait stalled after this many quiet seconds "
                         "(0 = derive from --lease-seconds + 120)")
    ap.add_argument("--down-seconds", type=int, default=5,
                    help="how long the worker stays dead before restarting")
    ap.add_argument("--kill-cmd", default="docker compose kill -s SIGKILL worker",
                    help="command that hard-kills the worker(s); must kill ALL of them")
    ap.add_argument("--restart-cmd", default="docker compose up -d worker",
                    help="command that brings the worker back")
    args = ap.parse_args()
    if not args.stall_seconds:
        args.stall_seconds = args.lease_seconds + 120

    print(f"base url    {BASE}")
    print(f"tenants     backfill={args.bench_user!r}  search={args.search_user!r}")
    print(f"stall       {args.stall_seconds}s quiet (lease {args.lease_seconds}s + 120s grace)")
    st, _, _ = _req("GET", "/api/health", timeout=10)
    if st != 200:
        sys.exit(f"GET /api/health -> {st}. Start the app first (docker compose up).")

    if args.accept_only:
        print("\n== accept latency only ==")
        accept = measure_accept_latency(args.bench_user, args.accept_n)
        results = {"accept_latency_p95_ms": {"value": round(accept, 1),
                                             "target": SLA["accept_latency_p95_ms"],
                                             "pass": accept <= SLA["accept_latency_p95_ms"]}}
        failures = [] if results["accept_latency_p95_ms"]["pass"] else ["accept_latency_p95_ms"]
        print(f"[{'PASS' if not failures else 'FAIL'}] accept_latency_p95_ms: "
              f"{accept:.1f} (target {SLA['accept_latency_p95_ms']})")
    else:
        results, failures = (resilience_run(args) if args.resilience else main_run(args))

    if args.json_out:
        pathlib.Path(args.json_out).write_text(json.dumps(results, indent=2))
        print(f"wrote {args.json_out}")

    print(f"\n{'ALL SLAs PASS' if not failures else 'SLA FAILURES: ' + ', '.join(failures)}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
