# Phase 0 Research: Slide Decks as a Third Source Type

**Feature**: `002-slide-deck-source` | **Date**: 2026-07-28 | **Spec**: [spec.md](./spec.md)

Every unknown in the plan's Technical Context is resolved here. The spec's pre-decided constraints
(D-001…D-015) are *inputs*, not questions — nothing below reopens them.

---

## R-001 — How is a PDF slide rendered to an image?

**Decision**: `pypdfium2` (new dependency), rendering each page to a JPEG in the worker.

**Rationale**: It ships self-contained manylinux/macOS wheels around Google's PDFium — no system
package, no separate binary, no model download, and it works offline with no API key (Principle
III). Rendering is a two-line call (`page.render(scale=...).to_pil()`), and PIL is already a
dependency (`llm.py` downscales frames with it).

**Alternatives considered**:

- **PyMuPDF / `fitz`** — fastest and highest quality, but AGPL-licensed. Adding an AGPL library to
  a project distributed as a Docker image is a licensing decision nobody asked for. Rejected.
- **`pdf2image` + poppler-utils** — needs a system package *and* shells out per page, and poppler's
  `pdftoppm` is slower than PDFium for the same output. Rejected: a system dependency is a worse
  cost than a Python wheel when the wheel exists.
- **Rendering with the same LibreOffice invocation that converts PPTX (R-002)** — would make PDF
  decks depend on the converter too, breaking D-004's "normalize once, then one path" and making a
  PDF deck fail when LibreOffice is missing. Rejected.

---

## R-002 — How is a PPTX normalized to PDF?

**Decision**: LibreOffice headless — `soffice --headless --convert-to pdf --outdir <scratch>
<file>` — run as a subprocess in the worker, with a timeout. `libreoffice-impress` is added to the
Dockerfile. A missing binary or a non-zero exit ends the item `failed` with a reason naming
conversion (D-004, FR-015).

**Rationale**: There is no usable pure-Python PPTX renderer. `python-pptx` parses the XML but
cannot lay out or rasterize a slide, so it cannot produce the "what the slide looks like" image
this feature is built on. LibreOffice is the only offline, keyless, self-hostable converter with
credible PPTX fidelity, and it is what every comparable pipeline uses.

**Accepted cost** (already accepted by D-004): `libreoffice-impress` adds roughly 400–600 MB to
the image and the first conversion in a container pays a one-off profile-creation cost of a few
seconds. Recorded here so it is not rediscovered as a surprise.

**Alternatives considered**:

- **A hosted conversion API** — keyless self-hosting is a constitutional invariant for retrieval,
  and making *ingest* depend on a third-party account for one of two accepted formats contradicts
  the spirit of Principle III as well as D-004's "conversion unavailable ⇒ fail loudly". Rejected.
- **`python-pptx` text-only ingest for PPTX** — explicitly forbidden by D-004/FR-015 ("MUST NOT be
  silently indexed as text-only"). Rejected by the spec, recorded for completeness.
- **Installing full `libreoffice`** — `libreoffice-impress` pulls only the Impress filters and
  core; the full suite adds Writer/Calc/Base for nothing. Rejected.

**Failure mapping**: `FileNotFoundError` on `soffice` → `"PPTX conversion unavailable: LibreOffice
is not installed"`; non-zero exit or no output file → `"PPTX conversion failed: <detail>"`;
`subprocess.TimeoutExpired` → `"PPTX conversion timed out"`.

---

## R-003 — How is a slide's text extracted?

**Decision**: reuse `src/ingest/paper.py::parse_pages()` **as-is** on the normalized PDF.

**Rationale**: It already does exactly the three things the deck flow needs, in the right order and
before extracting anything: reject encrypted documents, reject a zero-page document, and enforce a
**500-page ceiling** — which is numerically the same as the deck's 500-slide ceiling (FR-011,
D-012), so the constant is reused rather than duplicated. Reuse over re-implementation is Principle
I applied literally: the deck flow gets three of its FR-010 failure reasons for free.

The only semantic difference is what happens when a document yields no text: papers fail
(001's rule) and decks must not (D-010/FR-021). That check does **not** live in `parse_pages` — it
is in `t_ingest_paper` — so the deck path simply does not perform it. No change to `paper.py`.

**Alternatives considered**: extracting text with `pypdfium2` (one library instead of two open
handles). Rejected — it would be new code doing what tested existing code already does, plus a
duplicate re-implementation of the encryption/zero-page/limit guards.

---

## R-004 — How is a slide's text chunked?

**Decision**: reuse `src/ingest/paper.py::chunk_pages()`, mapping its `page` field to `slide` when
the payload is built.

**Rationale**: A typical slide holds well under `CHUNK_CHARS` (1000) of text, so `chunk_pages`
yields exactly one chunk per slide — the natural unit — while a dense appendix slide splits safely
instead of being truncated. It already refuses to chunk across page (slide) boundaries, which is
precisely the "a chunk belongs to exactly one slide" property FR-017 needs. Zero new chunking code.

**Consequence**: a slide *can* produce more than one text point. Fusion buckets by `(item, slide)`
and keeps the best hit per modality, so multiple chunks on one slide still collapse to one citation
(FR-027, Scenario 2.2). This is correct, not a workaround.

---

## R-005 — Where does a rendered slide image live, and how is it addressed?

**Decision**: the existing per-item frame prefix, with the **slide number as the index**:
`storage.frame_key(user_id, item_id, slide)` → `frames/{user}/{item}/{slide:06d}.jpg`, slide
counting from 1.

**Rationale**: D-013 requires a slide's image to be addressable from its slide number *alone*, so
a text-only retrieval can still show the right thumbnail (FR-035). Making the storage index *be*
the slide number makes that a pure function with no lookup: the citation builder calls the existing
`_thumb_url(user_id, item_id, slide)` and is done. It also inherits, with no new code:
`delete_prefix(frame_prefix(...))` purging on delete (FR-009) and on re-run (FR-018), presigned GET
thumbnails, and the local-dev `/api/frame/...` fallback. No new serving route, no new key prefix,
no new signing scheme.

**Note on the frame index namespace**: video frames are 0-based; deck slides are 1-based. They
never share an item id, so no collision is possible — `point_id = uuid5("{item}:{index}")` stays
deterministic and unique either way.

**Alternatives considered**: a `slides/` key prefix. Rejected — it would need a new config
constant, a new delete call in `api/videos.py::delete`, and a new thumbnail URL branch, to store
the same bytes in a different folder.

---

## R-006 — At what resolution and format are slides rendered?

**Decision**: JPEG, quality 80, rendered so the long edge is **1024 px** — module constants in the
new `src/ingest/deck.py`, not environment knobs.

**Rationale**: 1024 px comfortably exceeds both consumers: CLIP encodes at 224 px, and the answer
path downscales to `LLM_IMAGE_MAX_PX` (512) before sending. It leaves headroom for a reader
zooming a thumbnail without storing near-source-size images for a 500-slide deck. Constants rather
than knobs because Principle I forbids unrequested configurability and the spec adds no rendering
knob. `THUMB_WIDTH` (480) is deliberately *not* reused: it is the video-sampling knob, and small
text on a slide is unreadable at 480 px.

---

## R-007 — What counts as "sparse text", and how many slides get captioned?

**Decision**: a slide is sparse when its extracted text, stripped, is **shorter than 120
characters**. At most **20 slides per deck** are captioned — the sparsest first. Both are module
constants in `src/ingest/deck.py`.

**Rationale**: The spec leaves the definition to the implementation and requires only that
text-rich slides are not captioned and that the per-deck count is bounded by a fixed constant
(FR-024). 120 chars is `MIN_CHUNK_CHARS` from `paper.py` — the threshold this codebase already
uses for "too short to stand as its own chunk" — so the same number means the same thing in both
places. 20 caps a deck's captioning at 20 vision calls regardless of size, which keeps the worst
case bounded for a 500-slide image-only deck. Ordering by sparsest-first means a fully image-only
deck spends its budget on its first 20 slides deterministically.

---

## R-008 — How is a caption kept distinguishable from text printed on the slide?

**Decision**: a caption is indexed as its **own point**, separate from that slide's extracted-text
points, and its `text` payload begins with the literal prefix
`"Slide image description (generated): "`.

**Rationale**: D-006/FR-025 requires the distinction to hold *wherever* the evidence is shown —
the citation card, the modal, the LLM prompt, and the no-LLM `_fallback_answer`. Carrying the mark
in the text itself makes that true in all four places with zero plumbing: every one of them already
renders `payload["text"]` verbatim. A boolean payload flag would need a conditional at each of the
four sites and would be silently lost at any site that forgot it — the exact failure SC-008
measures.

Keeping the caption as a separate point (rather than appending it to the slide's text) guarantees
the other half: a verbatim slide-text hit is never contaminated by machine prose. Both points share
`(item, slide)`, so they fuse into the same citation regardless (R-004's consequence).

---

## R-009 — What produces the caption?

**Decision**: `llm.answer()` with a single image moment, using the model resolved by
`rag.search.resolve_llm(user_id)` (tenant model first, server `LLM_*` config second, `None` third).
Wrapped so any exception, and the `None` case, leave the deck fully indexed (D-005/FR-023).

**Rationale**: This is precisely the transcript branch's precedent, which the spec names as the
model to follow. It reuses the existing provider fan-out (openai / nvidia / anthropic), the
existing per-tenant model resolution, and the existing image downscaling, adding no provider code.
`resolve_llm` lives in `src/rag/search.py` but touches only `db` and `llm`, so importing it from
the worker pulls in nothing heavy.

**Alternatives considered**: a dedicated captioning config (`CAPTION_MODEL`, `CAPTION_PROVIDER`).
Rejected — unrequested knobs, and a tenant with their own model would then need to configure it
twice.

---

## R-010 — What shape does the generalized fusion rule take?

**Decision**: replace the `is_paper` conditional in `_fuse()` with one kind-aware **bucket key**
helper, and gate the cross-modal boost on the window being a *video* window.

```text
locator(hit)  = hit["page"]  when kind == "paper"
                hit["slide"] when kind == "deck"
                None         otherwise (video)

same window   = same item AND (
                    locator is not None  ->  equal locators
                    locator is None      ->  window is also locator-less
                                             AND |Δt| <= FUSION_WINDOW_S   # unchanged
                )
score         = best frame rrf + best text rrf
                × CROSS_MODAL_BOOST only when locator is None and both modalities present
```

**Rationale**: FR-028 explicitly requires *one* kind-aware rule rather than a third parallel
branch, and Principle II requires the video predicate to survive character-for-character (SC-009).
Both hold: the video arm of the condition is the existing expression, verbatim; only its guard
changes from `not w.get("is_paper")` to `w.get("locator") is None`.

Restricting the boost to locator-less windows implements D-009/FR-032 for decks **and is a no-op
for papers and videos**: papers only ever produce text hits, so the boost could never fire for one,
and video windows keep `locator is None` and therefore keep the boost unchanged. This is why the
boost decision costs one guard rather than a new rule.

`_cap_per_paper` generalizes to `_cap_per_document` on the same axis — cap when `locator is not
None` — which is exactly D-008's "one shared rule for document-kind items", leaving videos
uncapped.

**Alternatives considered**: adding a parallel `is_deck` branch alongside `is_paper`. Rejected by
FR-028. A full "grouping strategy" abstraction with per-kind classes. Rejected by Principle I —
three kinds do not justify a strategy object.

---

## R-011 — How does a deck get through the presign gate?

**Decision**: extend the existing `ALLOWED_UPLOAD_TYPES` tuple in `src/config.py` to accept
`application/pdf` and the PPTX media type
(`application/vnd.openxmlformats-officedocument.presentationml.presentation`), and reword the 415
message.

**Rationale**: `ALLOWED_UPLOAD_TYPES` is a module constant, not an env var, so widening it adds no
knob and leaves `.env.example` untouched (Principle I's corollary). The presign endpoint does not
know the caller's intended kind and should not need to — the worker validates the real bytes by
magic number and fails with an unsupported-type reason if they lie (FR-010). Registration still
re-verifies prefix and object (FR-002).

**Accepted consequence**: a caller may now presign a PDF and register it as a `video`. The worker
fails it at ffmpeg with a clear error, exactly as it does today for any non-video upload — this is
not a new hole.

---

## R-012 — What id does a deck get?

**Decision**: `dk_<10 hex>` for a URL-registered deck. An uploaded deck keeps the `up_<10 hex>` id
minted by `/presign`, like every other upload.

**Rationale**: Mirrors `pp_` for papers and `yt_`/`up_` for videos: the prefix reflects how the
item arrived, and `kind` — never the prefix — is what identifies a deck (D-001/D-002). `is_sample`
matching is prefix-based on the sample YouTube ids and is unaffected.

---

## R-013 — What is a deck's content identity for duplicate detection?

**Decision**: SHA-256 of the **original** bytes, computed before conversion, stored in
`source_hash`; `db.find_duplicate` is used unchanged.

**Rationale**: Hashing pre-conversion makes the identity a property of what the operator supplied.
LibreOffice's PDF output embeds a creation timestamp, so hashing post-conversion would make the
same PPTX hash differently on every run and defeat duplicate detection entirely.

---

## R-014 — Where does the deck's byte handling differ by arrival mode?

**Decision**: URL-registered → fetch to worker scratch, hash, discard in a `finally` (mirrors the
paper path, FR-022/D-014). Uploaded → `storage.download_to()` into scratch, hash, discard the
scratch copy; the stored object stays (existing upload behaviour, so its citation can link to it).
Either way the *normalized* PDF and every intermediate render are scratch and are removed.

**Rationale**: This is D-014 restated as code shape. It falls out of reusing `fetch_pdf` for the
URL case and `storage.download_to` for the upload case; nothing new is invented.

**Fetch validation**: `paper.fetch_pdf()` validates magic bytes `%PDF-`, so it cannot serve the
PPTX-by-URL case. The deck module needs its own fetch that accepts both signatures (`%PDF-` and
the ZIP magic `PK\x03\x04` for PPTX) and maps status/content-type failures to the same reason
strings. This is the one place where deck acquisition is genuinely not paper acquisition.

---

## R-015 — What does the browser UI need?

**Decision**: one kind-aware branch in `renderSources()` and `playCitation()` — the two places that
currently test `c.kind === "paper"` — so a deck citation shows its thumbnail, is labelled
`slide N`, and opens its deeplink instead of a player. No deck registration control is added.

**Rationale**: SC-005 ("0% of deck citations display a playback timestamp, `00:00`, or a media
playback URL") is measured on what the user sees, so leaving the UI alone would fail it: a deck
citation carries `kind: "deck"`, so the existing `isPaper` test is false and it would fall through
to the video branch and render a timestamp and a player. The change is therefore in scope and
minimal — the Out of Scope entry excludes UI work *beyond* citation rendering, which this is not.
Registration UI stays out (the spec's operator flow is the API).

The natural shape is to replace `isPaper` with `isDoc = c.kind === "paper" || c.kind === "deck"`
for the "no player, open the source" behaviour, and keep the thumbnail suppression paper-only —
a deck *does* have a thumbnail, a paper never does.

---

## R-016 — Do any statuses, knobs, or scheduler changes appear?

**Decision**: none. Deck stages reuse `fetching` (acquire + convert), `sampling` (render + upload
slide images), `embedding` (CLIP + text index) verbatim, so `INFLIGHT_STATUSES`,
`count_inflight()`, `wfq_claim()`, and `dispatcher.py` are untouched (FR-007, FR-040…FR-042).

**Rationale**: This is D-011's payoff and, as in feature 001, User Story 4 becomes verification
work rather than implementation work. Recorded explicitly so the task list does not invent work
here.

---

## Resolved unknowns summary

| # | Unknown | Resolution |
|---|---------|------------|
| R-001 | PDF → image | `pypdfium2` (new dep) |
| R-002 | PPTX → PDF | LibreOffice headless, `libreoffice-impress` in Dockerfile |
| R-003 | Slide text | reuse `paper.parse_pages()` (gives encryption/zero/500 guards free) |
| R-004 | Chunking | reuse `paper.chunk_pages()`, `page` → `slide` |
| R-005 | Image key | `frame_key(user, item, slide)`, slide-numbered, 1-based |
| R-006 | Render size | 1024 px long edge, JPEG q80, module constants |
| R-007 | Sparse / cap | `< 120` chars sparse; ≤ 20 captions/deck, sparsest first |
| R-008 | Caption honesty | own point + `"Slide image description (generated): "` prefix |
| R-009 | Caption model | `llm.answer()` via `resolve_llm()`, failure-swallowed |
| R-010 | Fusion | one `locator`-keyed rule; boost gated on `locator is None` |
| R-011 | Presign | widen `ALLOWED_UPLOAD_TYPES` (module constant, no new knob) |
| R-012 | Ids | `dk_` for URL decks, `up_` for uploaded decks |
| R-013 | Dedup | SHA-256 of original bytes, pre-conversion |
| R-014 | Bytes | URL → scratch+discard; upload → stored object retained |
| R-015 | UI | kind-aware branch in the two existing `isPaper` sites |
| R-016 | Statuses/knobs/scheduler | no change at all |

**No NEEDS CLARIFICATION items remain.**
