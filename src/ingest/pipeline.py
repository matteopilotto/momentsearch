"""Per-video ingest pipeline — a Prefect flow of three stage-tasks.

pending -> fetching -> sampling -> embedding -> indexed | skipped | failed

Stages:
  1. fetch    acquire the source into worker scratch (bucket download for
              uploads, yt-dlp for YouTube), hash it, skip duplicates
  2. sample   ffmpeg pipe-to-memory keyframes -> pHash dedup -> thumbnails
              batch-uploaded to object storage
  3. embed    CLIP-embed the surviving frames (batched) -> idempotent Qdrant
              upsert (deterministic IDs, user_id-tagged)

Orchestration: Prefect Cloud. The API triggers a deployment run (src/jobs.py);
worker.py serves this flow and picks runs up. Each task carries its own retry
policy — a completed stage is not re-run when a later one fails and retries.

Postgres remains the business-status source of truth: tasks update the videos
row; Prefect Cloud's UI is the operational view (logs, retries, run history).
"""
from __future__ import annotations

import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from prefect import flow, task

from .. import db, storage
from ..config import CLIP_BATCH, EMBED_VERSION
from ..rag import vector_store
from ..rag.embeddings import embed_jpegs
from . import fetch as fetch_mod
from .dedup import dedup
from .frames import Frame, sample

_UPLOAD_POOL = 8  # concurrent thumbnail PUTs (I/O-bound)
_PAPER_EMBED_BATCH = 32  # chunks per embed_docs() call — own knob, not CLIP_BATCH (text branch)


@task(name="fetch", retries=2, retry_delay_seconds=[30, 120])
def t_fetch(video_id: str, user_id: str) -> str:
    """Source video -> worker scratch file; duplicate check via source_hash.

    Returns "" when the content is a duplicate of an already-indexed video for
    this user (row marked 'skipped' — a plain outcome, not a retryable error).
    """
    db.set_status(video_id, "fetching")
    row = db.get_video(video_id)
    if row is None:
        raise ValueError(f"no manifest row for {video_id}")

    if row["source"] == "youtube":
        path, title = fetch_mod.fetch_youtube(row["url"], video_id)
        source_hash = video_id  # the YouTube id IS the content identity
        db.set_status(video_id, "fetching", title=title, source_hash=source_hash)
    else:
        path = fetch_mod.fetch_upload(row["storage_key"], video_id)
        source_hash = fetch_mod.sha256_file(path)
        db.set_status(video_id, "fetching", source_hash=source_hash)

    dup = db.find_duplicate(user_id, source_hash, exclude_id=video_id)
    if dup:
        path.unlink(missing_ok=True)
        db.set_status(video_id, "skipped", error=f"duplicate of {dup['id']}")
        return ""
    return str(path)


@task(name="sample")
def t_sample(video_id: str, user_id: str, path: str) -> list[Frame]:
    """Keyframes in memory -> pHash dedup -> thumbnails to object storage."""
    db.set_status(video_id, "sampling", progress=0.0)
    frames = sample(Path(path))
    if not frames:
        raise RuntimeError("No frames could be extracted from the video.")
    kept = dedup(frames)
    print(f"[sample] {video_id}: {len(frames)} sampled -> {len(kept)} after dedup")

    # Idempotent re-run: clear any thumbnails a previous attempt left behind.
    storage.delete_prefix(storage.frame_prefix(user_id, video_id))
    done = 0

    def _put(i_f: tuple[int, Frame]) -> None:
        nonlocal done
        i, f = i_f
        storage.put_bytes(storage.frame_key(user_id, video_id, i), f.jpeg, "image/jpeg")
        done += 1
        if done % 25 == 0:
            db.set_progress(video_id, done / len(kept))

    with ThreadPoolExecutor(max_workers=_UPLOAD_POOL) as ex:
        list(ex.map(_put, enumerate(kept)))
    db.set_progress(video_id, 1.0)
    return kept


@task(name="embed-index", retries=2, retry_delay_seconds=60)
def t_embed_index(video_id: str, user_id: str, frames: list[Frame]) -> int:
    """Batched CLIP embeddings -> idempotent multi-tenant Qdrant upsert."""
    db.set_status(video_id, "embedding", progress=0.0)
    vector_store.ensure_collection()
    vector_store.delete_video(user_id, video_id)  # drop stale points from prior runs

    total = 0
    for start in range(0, len(frames), CLIP_BATCH):
        batch = frames[start:start + CLIP_BATCH]
        vectors = embed_jpegs([f.jpeg for f in batch])
        vector_store.upsert_frames(
            user_id, video_id,
            ids=range(start, start + len(batch)),
            vectors=vectors,
            payloads=[{"user_id": user_id, "video_id": video_id, "ms": f.ms,
                       "idx": start + i, "modality": "frame",
                       "t_start": f.ms / 1000.0, "t_end": f.ms / 1000.0,
                       "embed_version": EMBED_VERSION}
                      for i, f in enumerate(batch)],
        )
        total += len(batch)
        db.set_progress(video_id, total / len(frames))
    db.set_status(video_id, "indexed", frame_count=total,
                  embed_version=EMBED_VERSION, progress=1.0)
    return total


@task(name="transcript", retries=1, retry_delay_seconds=30)
def t_transcript(video_id: str, user_id: str) -> int:
    """YouTube captions -> time chunks -> bge -> text collection (the 2nd
    branch). Best-effort: uploads have no captions, some videos have none, and
    any failure just leaves the video visual-only — never fails the flow.
    Runs AFTER embed-index (whose delete clears both branches first)."""
    from ..config import ENABLE_TRANSCRIPT, TEXT_EMBED_VERSION
    from ..rag.embeddings import embed_docs
    from .transcript import chunk_cues, fetch_transcript

    if not ENABLE_TRANSCRIPT:
        return 0
    row = db.get_video(video_id) or {}
    if row.get("source") != "youtube" or not row.get("url"):
        return 0  # uploaded files have no caption track
    try:
        chunks = chunk_cues(fetch_transcript(row["url"], video_id))
        if not chunks:
            print(f"[transcript] {video_id}: no captions — visual-only")
            return 0
        vector_store.ensure_text_collection()
        vecs = embed_docs([c["text"] for c in chunks])
        vector_store.upsert_chunks(user_id, video_id, vecs, payloads=[
            {"user_id": user_id, "video_id": video_id, "modality": "text",
             "t_start": c["t_start"], "t_end": c["t_end"],
             "ms": int(c["t_start"] * 1000), "text": c["text"],
             "embed_version": TEXT_EMBED_VERSION} for c in chunks])
        print(f"[transcript] {video_id}: indexed {len(chunks)} transcript chunks")
        return len(chunks)
    except Exception as exc:
        print(f"[transcript] {video_id}: failed ({type(exc).__name__}: {exc}) — visual-only")
        return 0


@task(name="ingest-paper", retries=1, retry_delay_seconds=30)
def t_ingest_paper(video_id: str, user_id: str) -> tuple[int | None, str | None]:
    """Fetch -> parse -> chunk -> embed -> index a PDF paper: this REPLACES
    fetch->sample->embed->transcript for kind="paper" rows (the flow branches
    before ever reaching those tasks). Nothing durable is written beyond the
    manifest row and its chunks (FR-027) — the PDF itself is worker scratch,
    unlinked below regardless of outcome.

    Returns (chunks_indexed, None) normally, or (None, dup_id) when the fetched
    content duplicates an already-indexed paper for this user.
    """
    from ..config import TEXT_EMBED_VERSION
    from ..rag.embeddings import embed_docs
    from . import paper as paper_mod

    db.set_status(video_id, "fetching")
    row = db.get_video(video_id)
    if row is None:
        raise ValueError(f"no manifest row for {video_id}")

    scratch = Path(tempfile.gettempdir()) / "momentsearch"
    path, source_hash = paper_mod.fetch_pdf(row["url"], scratch)
    try:
        db.set_status(video_id, "fetching", source_hash=source_hash)
        dup = db.find_duplicate(user_id, source_hash, exclude_id=video_id)
        if dup:
            db.set_status(video_id, "skipped", error=f"duplicate of {dup['id']}")
            return None, dup["id"]

        db.set_status(video_id, "embedding", progress=0.0)
        pages = paper_mod.parse_pages(path)
        if not any(p.strip() for p in pages):
            raise ValueError("no extractable text (scanned or image-only PDF?)")
        chunks = paper_mod.chunk_pages(pages)
        # FR-001a: a derived title must never overwrite an operator-supplied
        # one — set_status's title = COALESCE(%s, title) would do exactly
        # that if we always passed a derived title, so only derive when unset.
        derived_title = None if row["title"] else paper_mod.derive_title(path, row["url"])

        vector_store.ensure_text_collection()
        vector_store.delete_video(user_id, video_id)  # drop stale points from prior runs
        # Batched so updated_at heartbeats during embed — embed_docs() on every
        # chunk at once left large papers silent for minutes, which is longer
        # than a lease can safely be (db.reclaim_orphaned reads updated_at).
        for start in range(0, len(chunks), _PAPER_EMBED_BATCH):
            batch = chunks[start:start + _PAPER_EMBED_BATCH]
            vecs = embed_docs([c["text"] for c in batch])
            vector_store.upsert_chunks(user_id, video_id, vecs, payloads=[
                {"user_id": user_id, "video_id": video_id, "modality": "text",
                 "kind": "paper", "page": c["page"], "text": c["text"],
                 "embed_version": TEXT_EMBED_VERSION} for c in batch])
            db.set_progress(video_id, min(1.0, (start + len(batch)) / len(chunks)))

        db.set_status(video_id, "indexed", title=derived_title, frame_count=len(chunks),
                      embed_version=TEXT_EMBED_VERSION, progress=1.0)
        return len(chunks), None
    finally:
        path.unlink(missing_ok=True)


@task(name="ingest-deck", retries=1, retry_delay_seconds=30)
def t_ingest_deck(video_id: str, user_id: str) -> tuple[int | None, str | None]:
    """Fetch -> normalize (PPTX->PDF) -> parse -> render -> caption -> embed ->
    index a slide deck: this REPLACES fetch->sample->embed->transcript for
    kind="deck" rows (the flow branches before ever reaching those tasks).
    Every scratch file (original bytes, normalized PDF) is unlinked below
    regardless of outcome; only the rendered slide images and vector points
    are durable.

    Returns (slides_indexed, None) normally, or (None, dup_id) when the
    fetched content duplicates an already-indexed deck for this user.
    """
    from ..config import TEXT_EMBED_VERSION
    from ..rag.embeddings import embed_docs, embed_jpegs
    from . import deck as deck_mod
    from . import paper as paper_mod

    db.set_status(video_id, "fetching")
    row = db.get_video(video_id)
    if row is None:
        raise ValueError(f"no manifest row for {video_id}")

    scratch = fetch_mod.scratch_dir()
    if row["source"] == "upload":
        raw_path = fetch_mod.fetch_upload(row["storage_key"], video_id)
        source_hash = fetch_mod.sha256_file(raw_path)
    else:
        raw_path, source_hash = deck_mod.fetch_deck(row["url"], scratch)

    try:
        db.set_status(video_id, "fetching", source_hash=source_hash)
        dup = db.find_duplicate(user_id, source_hash, exclude_id=video_id)
        if dup:
            db.set_status(video_id, "skipped", error=f"duplicate of {dup['id']}")
            return None, dup["id"]

        pdf_path = deck_mod.convert_to_pdf(raw_path, scratch)
        try:
            pages = paper_mod.parse_pages(pdf_path)
            # FR-021/D-010: unlike a paper, zero extractable text is NOT a
            # failure here — an image-only deck must still index, carried by
            # its slide images.
            chunks = paper_mod.chunk_pages(pages)
            derived_title = (None if row["title"] else
                             deck_mod.derive_title(pdf_path, row["url"] or row["storage_key"]))

            db.set_status(video_id, "sampling", progress=0.0)
            slides = deck_mod.render_slides(pdf_path)
            storage.delete_prefix(storage.frame_prefix(user_id, video_id))
            if pdf_path != raw_path:          # PPTX was converted — the only copy we have
                pdf_key = storage.deck_pdf_key(user_id, video_id)
                storage.upload_file(pdf_path, pdf_key, "application/pdf")
            elif row["source"] == "upload":   # already a PDF in the bucket — reuse it, don't copy
                pdf_key = row["storage_key"]
            else:                             # URL-registered PDF — the origin URL is the link
                pdf_key = None
            if pdf_key:
                db.set_status(video_id, "sampling", pdf_key=pdf_key, progress=0.0)
            for i, s in enumerate(slides, start=1):
                storage.put_bytes(storage.frame_key(user_id, video_id, s.number),
                                  s.jpeg, "image/jpeg")
                if i % 25 == 0:
                    db.set_progress(video_id, i / len(slides))
            db.set_progress(video_id, 1.0)

            db.set_status(video_id, "embedding", progress=0.0)
            vector_store.ensure_collection()
            vector_store.ensure_text_collection()
            vector_store.delete_video(user_id, video_id)  # drop stale points from prior runs

            for start in range(0, len(slides), CLIP_BATCH):
                batch = slides[start:start + CLIP_BATCH]
                vectors = embed_jpegs([s.jpeg for s in batch])
                vector_store.upsert_frames(
                    user_id, video_id,
                    ids=[s.number for s in batch],
                    vectors=vectors,
                    payloads=[{"user_id": user_id, "video_id": video_id, "modality": "frame",
                              "kind": "deck", "slide": s.number, "idx": s.number,
                              "embed_version": EMBED_VERSION} for s in batch],
                )
                db.set_progress(video_id, min(1.0, (start + len(batch)) / len(slides)))

            # Best-effort captions for sparse-text slides — never fails the
            # deck, and empty (zero captions) whenever no model is configured
            # (D-005/FR-023, Principle III).
            captions = deck_mod.caption_slides(slides, pages, user_id)
            if captions:
                print(f"[deck] {video_id}: captioned {len(captions)} sparse slide(s)")
            text_points = [{"slide": c["page"], "text": c["text"]} for c in chunks]
            text_points += [{"slide": slide_num, "text": f"{deck_mod.CAPTION_PREFIX}{caption}"}
                            for slide_num, caption in captions.items()]
            if text_points:
                vecs = embed_docs([p["text"] for p in text_points])
                vector_store.upsert_chunks(user_id, video_id, vecs, payloads=[
                    {"user_id": user_id, "video_id": video_id, "modality": "text",
                     "kind": "deck", "slide": p["slide"], "text": p["text"],
                     "embed_version": TEXT_EMBED_VERSION} for p in text_points])

            db.set_status(video_id, "indexed", title=derived_title, frame_count=len(slides),
                          embed_version=EMBED_VERSION, progress=1.0)
            return len(slides), None
        finally:
            if pdf_path != raw_path:
                pdf_path.unlink(missing_ok=True)
    finally:
        raw_path.unlink(missing_ok=True)


@flow(name="ms-ingest-video", log_prints=True, timeout_seconds=3600)
def ingest_video(video_id: str, user_id: str) -> dict:
    attempt = db.bump_attempts(video_id)
    row = db.get_video(video_id)
    if row is not None and row.get("kind") == "deck":
        try:
            n, dup_id = t_ingest_deck(video_id, user_id)
            if dup_id:
                print(f"[ingest] {video_id} skipped (duplicate of {dup_id})")
                return {"video_id": video_id, "skipped": True}
            print(f"[ingest] {video_id} indexed: {n} slides (attempt {attempt})")
            return {"video_id": video_id, "slides": n}
        except Exception as exc:
            db.set_status(video_id, "failed", error=f"{type(exc).__name__}: {exc}")
            raise  # Prefect marks the run Failed; full trace in the Cloud UI

    if row is not None and row.get("kind") == "paper":
        try:
            n, dup_id = t_ingest_paper(video_id, user_id)
            if dup_id:
                print(f"[ingest] {video_id} skipped (duplicate of {dup_id})")
                return {"video_id": video_id, "skipped": True}
            print(f"[ingest] {video_id} indexed: {n} paper chunks (attempt {attempt})")
            return {"video_id": video_id, "chunks": n}
        except Exception as exc:
            db.set_status(video_id, "failed", error=f"{type(exc).__name__}: {exc}")
            raise  # Prefect marks the run Failed; full trace in the Cloud UI

    path: str | None = None
    try:
        path = t_fetch(video_id, user_id)
        if not path:  # duplicate — already marked 'skipped' by t_fetch
            print(f"[ingest] {video_id} skipped (duplicate content)")
            return {"video_id": video_id, "skipped": True}
        frames = t_sample(video_id, user_id, path)
        n = t_embed_index(video_id, user_id, frames)
        # Transcript branch AFTER frames (embed-index's delete clears both first).
        t = t_transcript(video_id, user_id)
        print(f"[ingest] {video_id} indexed: {n} frames + {t} transcript chunks (attempt {attempt})")
        return {"video_id": video_id, "frames": n, "transcript_chunks": t}
    except Exception as exc:
        db.set_status(video_id, "failed", error=f"{type(exc).__name__}: {exc}")
        raise  # Prefect marks the run Failed; full trace in the Cloud UI
    finally:
        if path:  # scratch only — durable copies live in object storage
            Path(path).unlink(missing_ok=True)
