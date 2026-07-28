"""Slide deck acquisition — fetch, normalize, render, and caption a deck.

Mirrors the shape of paper.py: fetch, parse (reused from paper.py), render,
and caption functions, all worker-only. `pypdfium2`, PIL, and `subprocess`
imports stay inside the functions so the API process (which only registers a
deck, never fetches, converts, or renders it) never loads them — the same
lazy-import discipline `rag/embeddings.py` uses for torch.

Every number below is a fixed constant, never a config knob (FR-011/FR-024).
"""
from __future__ import annotations

RENDER_LONG_EDGE_PX = 1024
JPEG_QUALITY = 80
SPARSE_TEXT_CHARS = 120
MAX_CAPTIONS_PER_DECK = 20
CAPTION_PREFIX = "Slide image description (generated): "
