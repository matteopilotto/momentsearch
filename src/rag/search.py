"""Read path: question -> retrieve -> gate -> cited answer (or honest abstain).

Retrieval is milliseconds; the multimodal LLM call is seconds and dominates
cost. So the shape is a confidence funnel: fetch KNN_K candidates, collapse
temporal near-duplicates, trim to TOP_K, and — Gate 1 — if even the best
score is below CONFIDENCE_THRESHOLD, abstain WITHOUT calling the LLM. That
one free check kills most hallucination risk. Generated answers get their
[n] citations validated; invented references are stripped.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from itertools import groupby
from typing import Any

from .. import config, db, llm, storage
from ..config import (BRANCH_TOP_K, CONFIDENCE_THRESHOLD, CROSS_MODAL_BOOST,
                      FUSION_WINDOW_S, RRF_K, TEXT_CONFIDENCE_THRESHOLD, TOP_K)
from . import vector_store
from .embeddings import embed_query, embed_text

ABSTAIN = ("I couldn't find that in your videos — nothing indexed looks "
           "related to the question (neither what's on screen nor what's said).")

# A fixed rule, not a configurable knob (FR-015a/FR-031): a paper's or a
# deck's own citations are capped so it can't crowd out every other source
# when it matches broadly. Videos are never capped.
MAX_CITATIONS_PER_DOCUMENT = 3


def _seconds(ms: int) -> str:
    s = ms // 1000
    return f"{s // 60:02d}:{s % 60:02d}"


def _agrees(w: dict) -> bool:
    """Whether a window earned the cross-modal agreement multiplier.

    A window keyed by a locator (a page, a slide) is one addressed artifact
    observed twice — its rendered image and its own text are two views of the
    same unit, not independent corroboration. A window keyed by time is formed
    when a frame and a spoken passage independently coincide at an instant,
    which is genuine agreement. The multiplier rewards the second, not the
    first — so it is a no-op for papers, which never produce a frame hit.
    """
    return w.get("locator") is None and {"frame", "text"} <= w["modalities"]


def _fuse(visual_hits: list[dict], text_hits: list[dict]) -> list[dict]:
    """Reciprocal-Rank-Fusion of the two branches into time windows.

    Raw scores are incomparable (CLIP ~0.3 vs bge ~0.7), so we rank each branch
    on its own and score by rank: rrf = 1/(RRF_K + rank). Then we bucket hits
    within FUSION_WINDOW_S seconds of each other (same video) into one 'moment',
    sum their rrf, and boost windows where BOTH modalities agree — two
    independent signals pointing at the same instant is the strongest evidence.
    """
    def ranked(hits, modality):
        out = []
        for rank, h in enumerate(hits):
            t = float(h.get("t_start", h.get("ms", 0) / 1000.0))
            out.append({**h, "modality": modality, "rrf": 1.0 / (RRF_K + rank), "t": t})
        return out

    def locator(h: dict) -> Any:
        # The one kind-aware key: a paper's page, a deck's slide, or None for
        # a video (which has no locator, only time). Never both at once — a
        # video_id belongs to exactly one kind.
        if h.get("kind") == "paper":
            return h.get("page")
        if h.get("kind") == "deck":
            return h.get("slide")
        return None

    windows: list[dict] = []
    # Hits arrive best-first (rrf desc), so the first hit landing in a window for
    # a given modality is that modality's best hit there.
    for h in sorted(ranked(visual_hits, "frame") + ranked(text_hits, "text"),
                    key=lambda x: x["rrf"], reverse=True):
        loc = locator(h)
        if loc is not None:
            # A paper or a deck slide has no time — bucket by (video_id,
            # locator) instead, or every chunk would land at t=0.0 and
            # collapse into one window (SC-003).
            w = next((w for w in windows if w["video_id"] == h["video_id"]
                      and w.get("locator") == loc), None)
        else:
            # Video predicate, character-for-character unchanged, plus excluding
            # locator-carrying windows (which never share a video_id with a video anyway).
            w = next((w for w in windows if w["video_id"] == h["video_id"]
                      and w.get("locator") is None
                      and abs(w["t"] - h["t"]) <= FUSION_WINDOW_S), None)
        if w is None:
            w = {"video_id": h["video_id"], "t": h["t"], "rrf": 0.0,
                 "modalities": set(), "frame": None, "text": None,
                 "kind": h.get("kind"), "locator": loc}
            windows.append(w)
        w["modalities"].add(h["modality"])
        slot = "frame" if h["modality"] == "frame" else "text"
        # Keep only the BEST hit per modality. Summing every hit would let a
        # burst of near-identical frames clustered in one 15s window inflate its
        # score past a genuine frame+transcript match — the bug that ranked a
        # silent frame-burst above the moment that actually answered.
        if w[slot] is None:
            w[slot] = h
    for w in windows:
        # Score = best frame + best transcript hit; ×boost when BOTH modalities
        # agree at this instant (two independent signals = strongest evidence).
        w["rrf"] = (w["frame"]["rrf"] if w["frame"] else 0.0) + \
                   (w["text"]["rrf"] if w["text"] else 0.0)
        w["boosted"] = _agrees(w)
        if w["boosted"]:
            w["rrf"] *= CROSS_MODAL_BOOST
    return windows


def _kind_ceilings(windows: list[dict]) -> dict:
    """The best fused score a kind could attain in *this* result set, from
    which branches its windows actually reached: len(branches)/RRF_K, times
    the agreement multiplier if any of its windows earned it. Coverage is
    observed here, not declared, so a kind is used opaquely (never compared to
    a literal) and a kind with zero windows simply has no entry — no reserved
    position, no division by zero to guard against."""
    by_kind: dict[Any, list[dict]] = {}
    for w in windows:
        by_kind.setdefault(w["kind"], []).append(w)
    return {
        kind: len(set().union(*(w["modalities"] for w in ws))) / RRF_K
              * (CROSS_MODAL_BOOST if any(w["boosted"] for w in ws) else 1.0)
        for kind, ws in by_kind.items()
    }


def _rebalance(windows: list[dict]) -> list[dict]:
    """Order windows by score adjusted for cross-kind ceiling, not raw rrf.

    adj = rrf / ceiling(kind) makes scores comparable across kinds: a kind
    that could only ever reach one branch is scaled up relative to one that
    reaches two or three, so ranking reflects relevance instead of which
    branches a kind's evidence happens to score on (research R-001). rrf
    itself is never mutated — the citation `score` field must keep reporting
    the unadjusted fused value (FR-021)."""
    ceilings = _kind_ceilings(windows)
    for w in windows:
        w["adj"] = w["rrf"] / ceilings[w["kind"]]
    ordered = sorted(windows, key=lambda w: -w["adj"])

    # Cross-kind tie-break: within each run of exactly-tied windows spanning
    # more than one kind, order the kind-groups by a fixed identity key so
    # repeated runs are deterministic (FR-004) without disturbing same-kind
    # ties, which must keep today's order (FR-003). This can't be folded into
    # the sort key above — "identity across kinds, insertion order within a
    # kind" is not a total order in general (research R-004) — so it is
    # applied only inside each tie run, where all members compare equal.
    def identity(w: dict) -> Any:
        return (w["video_id"], w["locator"] if w["locator"] is not None else w["t"])

    result: list[dict] = []
    for _, tie_run in groupby(ordered, key=lambda w: w["adj"]):
        tie_run = list(tie_run)
        if len({w["kind"] for w in tie_run}) <= 1:
            result.extend(tie_run)
            continue
        groups: dict[Any, list[dict]] = {}
        for w in tie_run:
            groups.setdefault(w["kind"], []).append(w)
        for kind in sorted(groups, key=lambda k: min(identity(w) for w in groups[k])):
            result.extend(groups[kind])
    return result


def _cap_per_document(windows: list[dict]) -> list[dict]:
    """After the RRF sort: keep at most MAX_CITATIONS_PER_DOCUMENT windows per
    document (paper or deck) id (its best-ranked locators survive), dropping
    the rest so their slots fall to the next-ranked evidence of any kind.
    Videos are never capped."""
    seen: dict[str, int] = {}
    kept = []
    for w in windows:
        if w.get("locator") is not None:
            n = seen.get(w["video_id"], 0)
            if n >= MAX_CITATIONS_PER_DOCUMENT:
                continue
            seen[w["video_id"]] = n + 1
        kept.append(w)
    return kept


def _deeplink(video: dict | None, video_id: str, ms: int) -> str:
    secs = ms // 1000
    if video and video.get("source") == "youtube" and video.get("url"):
        sep = "&" if "?" in video["url"] else "?"
        return f"{video['url']}{sep}t={secs}"
    return f"/api/video/{video_id}#t={secs}"


def _thumb_url(user_id: str, video_id: str, idx: int) -> str:
    """Browser-facing thumbnail URL. Presigned GET straight to the bucket when
    the provider supports it (an <img> tag can't send auth headers); the API
    serves the bytes itself only in local-dev mode."""
    if storage.presign_capable():
        return storage.presign_get(storage.frame_key(user_id, video_id, idx))
    return f"/api/frame/{video_id}/{idx:06d}.jpg?u={user_id}"


def _media_url(video: dict | None, user_id: str, video_id: str) -> str | None:
    """Playback URL for uploaded videos (YouTube plays via its own URL)."""
    if not video or video.get("source") != "upload" or not video.get("storage_key"):
        return None
    if storage.presign_capable():
        return storage.presign_get(video["storage_key"])
    return f"/api/video/{video_id}?u={user_id}"


def _deck_deeplink(video: dict | None, video_id: str, user_id: str, slide: int) -> str | None:
    """A slide deck's deeplink always opens the *source*, never a player
    (FR-034/SC-005): the stored PDF when we have one, the original URL for a
    URL-registered PDF deck, or None for a pre-change deck with neither —
    either way with #page=<slide>."""
    pdf_key = video.get("pdf_key") if video else None
    if pdf_key:
        base = (storage.presign_get(pdf_key) if storage.presign_capable()
               else f"/api/deck/{video_id}.pdf?u={user_id}")
        return f"{base}#page={slide}"
    if video and video.get("url"):
        return f"{video['url']}#page={slide}"
    return None


def retrieve(question: str, user_id: str, *, top_k: int | None = None,
             video_id: str | None = None,
             video_ids: list[str] | None = None) -> dict[str, Any]:
    """Multimodal retrieve: query BOTH branches (CLIP frames + transcript text),
    fuse by RRF into time windows, and return numbered moment-citations.

    Returns {citations, best_visual, best_text} — the two raw bests feed the
    confidence gate (RRF scores are too small to threshold on). video_ids scopes
    the search to chosen videos (UI select/unselect)."""
    k = top_k or TOP_K

    # Visual branch — CLIP text→image.
    vhits = vector_store.search(embed_text(question), user_id, top_k=BRANCH_TOP_K,
                                video_id=video_id, video_ids=video_ids)
    best_visual = vhits[0]["score"] if vhits else 0.0

    # Text branch — bge query→transcript-chunk (only if transcript is enabled).
    thits: list[dict] = []
    best_text = 0.0
    if config.ENABLE_TRANSCRIPT:
        thits = vector_store.search_text(embed_query(question), user_id,
                                         top_k=BRANCH_TOP_K, video_id=video_id,
                                         video_ids=video_ids)
        best_text = thits[0]["score"] if thits else 0.0

    windows = _cap_per_document(_rebalance(_fuse(vhits, thits)))[:k]
    videos = db.videos_by_ids(sorted({w["video_id"] for w in windows}))
    citations = []
    for i, w in enumerate(windows, 1):
        vid = w["video_id"]
        meta = videos.get(vid)
        fr, tx = w["frame"], w["text"]
        if w.get("kind") == "paper":
            # No time anchor exists for a paper — no ms/timestamp/idx/thumbnail/
            # media_url, and the deeplink targets the page instead of a second (FR-016).
            citations.append({
                "n": i,
                "kind": "paper",
                "video_id": vid,
                "title": (meta or {}).get("title") or vid,
                "url": (meta or {}).get("url"),
                "source": (meta or {}).get("source"),
                "page": w["locator"],
                "slide": None,
                "ms": None,
                "timestamp": None,
                "idx": None,
                "thumbnail": None,
                "media_url": None,
                "deeplink": f"{(meta or {}).get('url') or ''}#page={w['locator']}",
                "score": round(w["rrf"], 4),
                "transcript": (tx or {}).get("text"),
                "modalities": ["text"],
            })
            continue
        if w.get("kind") == "deck":
            # No time anchor exists for a deck slide either — the thumbnail is
            # ALWAYS present (computed from the slide number, never a Qdrant
            # lookup) even when only the text branch hit (FR-035/D-015).
            slide = w["locator"]
            citations.append({
                "n": i,
                "kind": "deck",
                "video_id": vid,
                "title": (meta or {}).get("title") or vid,
                "url": (meta or {}).get("url"),
                "source": (meta or {}).get("source"),
                "page": None,
                "slide": slide,
                "ms": None,
                "timestamp": None,
                "idx": slide,
                "thumbnail": _thumb_url(user_id, vid, slide),
                "media_url": None,
                "deeplink": _deck_deeplink(meta, vid, user_id, slide),
                "score": round(w["rrf"], 4),
                "transcript": (tx or {}).get("text"),
                "modalities": sorted(w["modalities"]),
            })
            continue
        # Anchor on the frame's exact timestamp when there is one (precise visual
        # seek); otherwise the transcript chunk's start.
        ms = int(fr["ms"]) if fr else int(w["t"] * 1000)
        idx = int(fr["idx"]) if fr else None
        citations.append({
            "n": i,
            "kind": "video",
            "video_id": vid,
            "title": (meta or {}).get("title") or vid,
            "url": (meta or {}).get("url"),
            "source": (meta or {}).get("source"),
            "page": None,
            "slide": None,
            "ms": ms,
            "timestamp": _seconds(ms),
            "idx": idx,
            "thumbnail": _thumb_url(user_id, vid, idx) if idx is not None else None,
            "media_url": _media_url(meta, user_id, vid),
            "deeplink": _deeplink(meta, vid, ms),
            "score": round(w["rrf"], 4),
            "transcript": (tx or {}).get("text"),
            "modalities": sorted(w["modalities"]),
        })
    return {"citations": citations, "best_visual": best_visual, "best_text": best_text}


def _where(c: dict[str, Any]) -> str:
    """A paper or a deck slide has no timestamp (Principle III: the no-LLM
    path must still work), so describe its page/slide instead of reading a
    None timestamp."""
    if c.get("kind") == "paper":
        return f"page {c['page']}"
    if c.get("kind") == "deck":
        return f"slide {c['slide']}"
    return c["timestamp"]


def _fallback_answer(citations: list[dict[str, Any]]) -> str:
    """No-LLM summary: rank the closest moments. Honest about being
    similarity, not synthesis."""
    top = citations[0]
    top_where = _where(top)
    label = "Closest match" if top.get("kind") in ("paper", "deck") else "Closest visual match"
    where = f"{top['title']} at {top_where}" if top.get("title") else top_where
    others = ", ".join(f"{_where(c)} [{c['n']}]" for c in citations[1:4])
    msg = f"{label}: {where} [{top['n']}] (similarity {top['score']})."
    if others:
        msg += f" Other relevant moments: {others}."
    return msg


_CITE_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


def _validate_citations(answer: str, n_frames: int) -> str:
    """Strip invented [n] references the model has no frame for."""
    def fix(m: re.Match) -> str:
        nums = [int(x) for x in re.split(r"\s*,\s*", m.group(1))]
        valid = [str(x) for x in nums if 1 <= x <= n_frames]
        return f"[{', '.join(valid)}]" if valid else ""
    return _CITE_RE.sub(fix, answer)


def _build_moments(user_id: str, citations: list[dict[str, Any]]) -> list[dict]:
    """Turn citations into what the LLM sees: each moment carries its frame
    image (if any) and/or its transcript excerpt (if any), numbered to match."""
    def frame_bytes(c):
        if c.get("idx") is None:
            return None
        try:
            return storage.get_bytes(storage.frame_key(user_id, c["video_id"], c["idx"]))
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=6) as ex:
        images = list(ex.map(frame_bytes, citations))
    return [{"image": img, "transcript": c.get("transcript"), "timestamp": c["timestamp"],
             "page": c.get("page"), "slide": c.get("slide"), "title": c.get("title")}
            for img, c in zip(images, citations)]


def resolve_llm(user_id: str) -> tuple[llm.LLMConfig | None, str]:
    """Which model answers for this tenant: their own hosted endpoint
    (ms_user_llms — e.g. a vLLM server) first, the server-wide LLM_* env
    config as fallback. Returns (config, source) with source in
    {"user", "server", "none"}."""
    row = db.get_user_llm(user_id)
    if row and row.get("model"):
        return llm.from_row(row), "user"
    cfg = llm.env_config()
    return (cfg, "server") if cfg else (None, "none")


def ask(question: str, user_id: str, *, top_k: int | None = None,
        video_id: str | None = None,
        video_ids: list[str] | None = None) -> dict[str, Any]:
    r = retrieve(question, user_id, top_k=top_k, video_id=video_id, video_ids=video_ids)
    citations = r["citations"]
    result: dict[str, Any] = {"question": question, "citations": citations}

    if not citations:
        result.update(answer="No relevant moments were found. Try ingesting a video first.",
                      llm_used=False, abstained=True)
        return result

    # Gate 1 — confidence on the RAW per-branch bests (not the RRF score).
    # Abstain only if NEITHER what's on screen nor what's said looks relevant.
    visual_ok = r["best_visual"] >= CONFIDENCE_THRESHOLD
    text_ok = r["best_text"] >= TEXT_CONFIDENCE_THRESHOLD
    if CONFIDENCE_THRESHOLD and not visual_ok and not text_ok:
        result.update(answer=ABSTAIN, llm_used=False, abstained=True)
        return result

    cfg, source = resolve_llm(user_id)
    if cfg is None:
        # No generative model — summarize the best matches instead of inventing.
        result.update(answer=_fallback_answer(citations), llm_used=False,
                      note=("Retrieval-only results. Connect your own model "
                            "(vLLM/Ollama/API) in settings, or set LLM_API_KEY "
                            "on the server, for a synthesized, grounded answer."))
        return result

    moments = _build_moments(user_id, citations)
    result["answer"] = _validate_citations(llm.answer(question, moments, cfg),
                                           len(citations))
    result["llm_used"] = True
    result["llm_source"] = source          # "user" = their own hosted model
    result["llm_model"] = cfg.model
    return result
