"""Slide deck acquisition — fetch, normalize, render, and caption a deck.

Mirrors the shape of paper.py: fetch, parse (reused from paper.py), render,
and caption functions, all worker-only. `pypdfium2`, PIL, and `subprocess`
imports stay inside the functions so the API process (which only registers a
deck, never fetches, converts, or renders it) never loads them — the same
lazy-import discipline `rag/embeddings.py` uses for torch.

Every number below is a fixed constant, never a config knob (FR-011/FR-024).
"""
from __future__ import annotations

import hashlib
import io
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

RENDER_LONG_EDGE_PX = 1024
JPEG_QUALITY = 80
SPARSE_TEXT_CHARS = 120
MAX_CAPTIONS_PER_DECK = 20
CAPTION_PREFIX = "Slide image description (generated): "

_USER_AGENT = "Mozilla/5.0 (compatible; MomentSearch/1.0; +https://github.com/traversaal-ai/momentsearch)"
_TIMEOUT_S = 30
_CONVERT_TIMEOUT_S = 300
_DECK_CONTENT_TYPES = (
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/octet-stream",
)


@dataclass
class Slide:
    number: int     # 1-based physical slide number
    jpeg: bytes     # rendered JPEG, long edge RENDER_LONG_EDGE_PX


def fetch_deck(url: str, dest_dir: Path) -> tuple[Path, str]:
    """Download `url` into `dest_dir`, validating it is actually a PDF or PPTX.

    Validation order (each maps to a distinct FR-010 failure reason):
    1. HTTP status — non-2xx -> "unreachable source: HTTP <code>"
    2. Content-Type — present and not pdf/pptx/octet-stream ->
       "not a slide deck: content-type <ct>" (checked BEFORE downloading the body)
    3. Magic bytes — first bytes must be "%PDF-" (PDF) or "PK\x03\x04" (PPTX, a
       zip container) -> "not a slide deck (expected PDF or PPTX)"

    Returns (path, sha256_of_bytes) of the ORIGINAL, pre-conversion bytes
    (R-013) — the path's extension reflects the detected format.
    """
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        resp = urllib.request.urlopen(req, timeout=_TIMEOUT_S)
    except urllib.error.HTTPError as exc:
        raise ValueError(f"unreachable source: HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise ValueError(f"unreachable source: {exc.reason}") from exc

    with resp:
        status = getattr(resp, "status", 200)
        if not (200 <= status < 300):
            raise ValueError(f"unreachable source: HTTP {status}")
        content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if content_type and content_type not in _DECK_CONTENT_TYPES:
            raise ValueError(f"not a slide deck: content-type {content_type}")

        dest_dir.mkdir(parents=True, exist_ok=True)
        stem = dest_dir / hashlib.sha1(url.encode()).hexdigest()
        h = hashlib.sha256()
        ext: str | None = None
        tmp = stem.with_suffix(".part")
        with tmp.open("wb") as out:
            first_chunk = True
            while chunk := resp.read(1 << 20):
                if first_chunk:
                    if chunk.startswith(b"%PDF-"):
                        ext = ".pdf"
                    elif chunk.startswith(b"PK\x03\x04"):
                        ext = ".pptx"
                    else:
                        tmp.unlink(missing_ok=True)
                        raise ValueError("not a slide deck (expected PDF or PPTX)")
                    first_chunk = False
                out.write(chunk)
                h.update(chunk)

    dest = stem.with_suffix(ext)
    tmp.rename(dest)
    return dest, h.hexdigest()


def convert_to_pdf(path: Path, dest_dir: Path) -> Path:
    """PPTX -> PDF via headless LibreOffice; a PDF passes through unchanged.

    Never falls back to text-only (D-004/FR-015): a missing binary, a failed
    conversion, or a timeout all raise a distinguishable ValueError.
    """
    if path.suffix.lower() == ".pdf":
        return path

    import subprocess

    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        result = subprocess.run(
            ["soffice", "--headless", "--convert-to", "pdf",
             "--outdir", str(dest_dir), str(path)],
            capture_output=True, text=True, timeout=_CONVERT_TIMEOUT_S,
        )
    except FileNotFoundError as exc:
        raise ValueError("PPTX conversion unavailable: LibreOffice is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError("PPTX conversion timed out") from exc

    out_path = dest_dir / f"{path.stem}.pdf"
    if result.returncode != 0 or not out_path.exists():
        detail = (result.stderr or result.stdout or "unknown error").strip()
        raise ValueError(f"PPTX conversion failed: {detail[:200]}")
    return out_path


def render_slides(pdf_path: Path) -> list[Slide]:
    """Render every page to a JPEG whose long edge is RENDER_LONG_EDGE_PX.

    A page whose render raises is skipped (it keeps no image evidence, but the
    deck otherwise proceeds); raises "no slide could be rendered" when zero
    pages render at all (Edge Cases).
    """
    import pypdfium2 as pdfium
    from PIL import Image

    pdf = pdfium.PdfDocument(str(pdf_path))
    slides: list[Slide] = []
    try:
        for i in range(len(pdf)):
            try:
                page = pdf[i]
                try:
                    width, height = page.get_size()
                    scale = RENDER_LONG_EDGE_PX / max(width, height)
                    bitmap = page.render(scale=scale)
                    try:
                        image = bitmap.to_pil().convert("RGB")
                    finally:
                        bitmap.close()
                finally:
                    page.close()
                buf = io.BytesIO()
                image.save(buf, format="JPEG", quality=JPEG_QUALITY)
                slides.append(Slide(number=i + 1, jpeg=buf.getvalue()))
            except Exception as exc:
                print(f"[deck] slide {i + 1}: render failed ({type(exc).__name__}: {exc}) — skipped")
    finally:
        pdf.close()

    if not slides:
        raise ValueError("no slide could be rendered")
    return slides


def derive_title(path: Path, source_ref: str) -> str:
    """PDF metadata /Title -> first heading on slide 1 -> source filename stem.

    Delegates to paper.derive_title(), whose logic works unchanged on a deck's
    normalized PDF and on either a URL or a storage key as the fallback
    reference (Path(...).stem works for both).
    """
    from . import paper as paper_mod

    return paper_mod.derive_title(path, source_ref)
