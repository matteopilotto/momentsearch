"""PDF paper acquisition — fetch, parse, chunk, and title a research paper.

Mirrors the shape of transcript.py: a fetch function, a parse function, a
chunk function, all pure and worker-only. `pypdf` imports stay inside the
functions so the API process (which only registers a paper, never fetches or
parses it) never loads the library.
"""
from __future__ import annotations

import hashlib
import re
import urllib.error
import urllib.request
from pathlib import Path

MAX_PAGES = 500
CHUNK_CHARS = 1000
MIN_CHUNK_CHARS = 120
MIN_TITLE_CHARS = 12
MAX_TITLE_LINES = 3

# Page 1 of a paper usually opens with a venue banner or a legal footnote, not
# the title. These are general categories, never per-paper strings.
_TITLE_JUNK = re.compile(
    r"^\s*(published as|under review|preprint|to appear|proceedings|arxiv:|doi:|issn|"
    r"copyright|©|accepted (at|as|to)|submitted to|journal of|workshop|"
    r"provided proper attribution|permission to make|licensed under|creative commons|"
    r"\d{4}\s*$)", re.I)
# A line that means the title block is over.
_TITLE_STOP = re.compile(r"(@|\babstract\b|\bintroduction\b|university|institute)", re.I)
# The accumulated title still looks unfinished -> keep joining the next line.
_TITLE_CONT = re.compile(r"[-:,]$|\b(for|of|and|the|with|in|to|via|a|an|on|at)$", re.I)

_USER_AGENT = "Mozilla/5.0 (compatible; MomentSearch/1.0; +https://github.com/traversaal-ai/momentsearch)"
_TIMEOUT_S = 30
_PDF_CONTENT_TYPES = ("application/pdf", "application/octet-stream")


def fetch_pdf(url: str, dest_dir: Path) -> tuple[Path, str]:
    """Download `url` into `dest_dir`, validating it is actually a PDF.

    Validation order (each maps to a distinct FR-006 failure reason):
    1. HTTP status — non-2xx -> "unreachable source: HTTP <code>"
    2. Content-Type — present and not pdf/octet-stream -> "not a PDF: content-type <ct>"
       (checked BEFORE downloading the body)
    3. Magic bytes — first 5 bytes must be "%PDF-" -> "not a PDF"

    Returns (path, sha256_of_bytes).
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
        if content_type and content_type not in _PDF_CONTENT_TYPES:
            raise ValueError(f"not a PDF: content-type {content_type}")

        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{hashlib.sha1(url.encode()).hexdigest()}.pdf"
        h = hashlib.sha256()
        with dest.open("wb") as out:
            first_chunk = True
            while chunk := resp.read(1 << 20):
                if first_chunk:
                    if not chunk.startswith(b"%PDF-"):
                        dest.unlink(missing_ok=True)
                        raise ValueError("not a PDF")
                    first_chunk = False
                out.write(chunk)
                h.update(chunk)

    return dest, h.hexdigest()


def parse_pages(path: Path) -> list[str]:
    """Extract per-page text. Raises before extracting anything when the
    document is encrypted, empty, or over MAX_PAGES."""
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        raise ValueError("PDF is encrypted or permission-restricted")
    n_pages = len(reader.pages)
    if n_pages == 0:
        raise ValueError("PDF has no pages")
    if n_pages > MAX_PAGES:
        raise ValueError(f"PDF has {n_pages} pages; the limit is {MAX_PAGES}")
    return [page.extract_text() or "" for page in reader.pages]


def chunk_pages(pages: list[str]) -> list[dict]:
    """Chunk within a page only, never across pages. Breaks on paragraph then
    sentence boundaries at ~CHUNK_CHARS; a trailing fragment shorter than
    MIN_CHUNK_CHARS folds into the previous chunk. No overlap."""
    chunks: list[dict] = []
    for page_num, text in enumerate(pages, start=1):
        text = text.strip()
        if not text:
            continue
        for piece in _split_page(text):
            piece = piece.strip()
            if not piece:
                continue
            if chunks and chunks[-1]["page"] == page_num and len(piece) < MIN_CHUNK_CHARS:
                chunks[-1]["text"] = f"{chunks[-1]['text']} {piece}"
            else:
                chunks.append({"page": page_num, "text": piece})
    return chunks


def _split_page(text: str) -> list[str]:
    """Greedily accumulate paragraphs (then sentences) into ~CHUNK_CHARS pieces."""
    paragraphs = [p for p in text.split("\n\n") if p.strip()] or [text]
    pieces: list[str] = []
    buf = ""
    for para in paragraphs:
        units = [para] if len(para) <= CHUNK_CHARS else _split_sentences(para)
        for unit in units:
            if buf and len(buf) + 1 + len(unit) > CHUNK_CHARS:
                pieces.append(buf)
                buf = unit
            else:
                buf = f"{buf} {unit}".strip()
    if buf:
        pieces.append(buf)
    return pieces


def _split_sentences(text: str) -> list[str]:
    sentences = re.split(r"(?<=[.!?])\s+", text)
    units: list[str] = []
    buf = ""
    for sent in sentences:
        if buf and len(buf) + 1 + len(sent) > CHUNK_CHARS:
            units.append(buf)
            buf = sent
        else:
            buf = f"{buf} {sent}".strip()
    if buf:
        units.append(buf)
    return units


def derive_title(path: Path, url: str) -> str:
    """PDF metadata /Title -> first non-empty line of page 1 -> URL filename stem."""
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    meta_title = (reader.metadata.title or "").strip() if reader.metadata else ""
    if meta_title and not _looks_like_filename(meta_title):
        return meta_title

    if reader.pages:
        first_page_text = reader.pages[0].extract_text() or ""
        heading = _title_from_first_page(first_page_text)
        if heading:
            return heading

    return Path(url).stem or "Untitled paper"


def _title_from_first_page(text: str) -> str:
    """First real heading on page 1: skip venue/legal boilerplate, join
    continuation lines, and repair hyphens broken across a line break."""
    out: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or _TITLE_JUNK.match(line):
            continue
        if _TITLE_STOP.search(line):
            if out:
                break
            continue
        out.append(line)
        joined = " ".join(out)
        if len(joined) >= MIN_TITLE_CHARS and not _TITLE_CONT.search(joined):
            break
        if len(out) >= MAX_TITLE_LINES:
            break
    return re.sub(r"(\w)-\s+(\w)", r"\1\2", re.sub(r"\s+", " ", " ".join(out))).strip()


def _looks_like_filename(title: str) -> bool:
    return bool(title) and (title.lower().endswith(".pdf") or "/" in title or "\\" in title)
