# Phase 0 Research: PDF Research Papers as a Second Source Type

**Feature**: [spec.md](./spec.md) | **Plan**: [plan.md](./plan.md) | **Date**: 2026-07-26

The spec carries no `[NEEDS CLARIFICATION]` markers — its five clarification answers already
settled the product-level unknowns. What remained were technical choices. Each is resolved below
against the codebase as it actually is, not against a generic Python-service default.

---

## R-001 — PDF text extraction library

**Decision**: `pypdf` (add to `requirements.txt`, no version pin beyond `>=5.0`, matching the
loose-lower-bound style already used there).

**Rationale**:

1. **Licence.** BSD-3-Clause. This matters more than it looks: the fastest option, PyMuPDF
   (`fitz`), is AGPL-3.0 and would put a copyleft obligation on a deployed service. That is not a
   trade this feature is allowed to make on the project's behalf.
2. **Page attribution is the API, not an extra.** `PdfReader(path).pages` is a list of page
   objects; `page.extract_text()` returns that page's text. FR-008 requires every chunk to carry
   the page it came from — with a per-page iteration that attribution is structural and cannot
   drift. There is no offset arithmetic to get wrong.
3. **Cheap page-count pre-check.** `len(reader.pages)` resolves from the page tree without
   extracting any text, so the 500-page rejection (FR-006a) happens *before* the expensive work,
   which is what "rejected … before any passage is indexed" requires.
4. **Encryption is a first-class flag.** `reader.is_encrypted` gives the distinguishable
   "unreadable/encrypted document" reason FR-006 asks for, without parsing a byte of content.
5. **Image weight.** Pure Python, no compiled extensions, no bundled binary. The Dockerfile
   already goes out of its way to avoid a ~6GB CUDA torch wheel; adding a C-extension PDF stack
   for marginal layout fidelity would cut against that care.

**Alternatives considered**:

| Option | Why rejected |
|---|---|
| **PyMuPDF (`fitz`)** | Fastest and best extraction quality, but AGPL-3.0. A licence change to the deployable is out of scope for a feature request. |
| **pdfplumber** | MIT and superior at *layout* (columns, tables) — but it is a layer over `pdfminer.six`, is markedly slower, and its strength is table/figure extraction, which the spec explicitly puts Out of Scope. Paying for a capability we are forbidden to use. |
| **pdfminer.six directly** | The engine under pdfplumber; usable, but page iteration is clumsier (`extract_pages` generator + layout objects) and there is no one-line encrypted/page-count check. More code for the same result. |
| **An external parsing API** | Violates Principle III in spirit (ingest would depend on a third-party key) and FR-012 in letter. Immediate no. |

**Accepted limitation**: `pypdf` extraction on a heavily two-column academic PDF can interleave
columns in reading order. This degrades chunk *coherence*, never page *attribution* — a chunk is
still definitively from page N, so SC-004 (100% page accuracy) is unaffected. Recorded here so a
later quality complaint is diagnosed as a known extraction limit rather than a page-numbering bug.

---

## R-002 — Fetching the PDF over HTTP

**Decision**: stdlib `urllib.request`, streamed to a scratch file in chunks, with an explicit
`User-Agent`, a redirect cap (urllib's default `HTTPRedirectHandler` already caps at 10), and a
timeout. No new HTTP dependency.

**Rationale**: The repo already reaches out over HTTP in exactly this style —
`src/rag/embeddings.py` drives the whole CLIP-service protocol on `urllib.request`, and
`src/seeding.py` health-checks with `urllib.request.urlopen`. Adding `requests` or `httpx` for one
download would be a new dependency to do what the codebase already does with the standard library.
(`httpx` is present transitively via Prefect, but depending on a transitive dep is worse than
either alternative.)

**Content validation, in this order** (each maps to a distinct FR-006 reason):

1. HTTP status — non-2xx → `unreachable` reason carrying the status code.
2. `Content-Type` — if present and not `application/pdf` / `application/octet-stream`, fail
   `not a PDF` **early, before downloading the body**. This is what catches an HTML landing page
   or a paywall interstitial.
3. Magic bytes — the first 5 bytes of the downloaded file must be `%PDF-`. This is the real check;
   `Content-Type` lies often enough that it cannot be trusted alone, and a 404 HTML error page
   served as `application/octet-stream` would otherwise reach `pypdf`.

**Alternatives considered**: `requests` (ubiquitous, but a new dep for zero new capability);
`httpx` (async-capable, irrelevant — this runs in a Prefect task in a worker subprocess, sync is
correct); `storage.download_to` (wrong layer — that is object-storage-to-scratch, and papers have
no object in storage by FR-027).

---

## R-003 — Chunking strategy and passage sizing

**Decision**: Chunk **within a page, never across pages**. Accumulate a page's text into passages
of ~1000 characters, breaking on paragraph then sentence boundaries, and attribute every passage
to that page. Two module constants in `src/ingest/paper.py`: `CHUNK_CHARS = 1000`,
`MIN_CHUNK_CHARS = 120` (shorter tail fragments are folded into the previous passage rather than
indexed as noise). No env knob (spec Assumptions: "no configurable page-window knob is
introduced"; the same reasoning applies to sizing).

**Rationale**:

- **The page-boundary edge case dissolves.** The spec requires "the passage is attributed to
  exactly one page — the page its text starts on". If chunking never crosses a page, that is true
  by construction and there is no boundary rule to implement, test, or get wrong.
- **~1000 characters matches the existing sensibility.** `TRANSCRIPT_CHUNK_SECONDS = 20` of
  speech is roughly 50–60 words ≈ 350–450 characters. Written academic prose is denser per unit of
  meaning than speech, so a somewhat larger passage is the equivalent "coherent evidence" unit,
  while staying well under bge-small's 512-token (~2000-character) input limit — beyond which the
  model silently truncates and the tail would be embedded as if it did not exist.
- **No overlap.** Overlap is the standard trick for recovering answers split across a boundary,
  but it duplicates vectors and, here, would let one page's near-duplicate passages compete for
  the same citation slot. FR-014 already collapses same-page passages to one citation, so overlap
  buys nothing and costs index size.

**Alternatives considered**: token-based chunking via a tokenizer (needs a tokenizer dependency in
the ingest path; character count is a fine proxy at this granularity); whole-page-as-one-chunk
(simplest, but a dense A4 page is ~3000+ characters — it would blow bge's input limit and silently
truncate two-thirds of every page); semantic/recursive splitters from a framework (a whole
framework dependency for `str.split`).

---

## R-004 — How papers bucket in `_fuse()` without touching the video path

**Decision**: Make the window-matching predicate conditional on the hit's `kind`, leaving the
video predicate character-for-character as it is:

- paper hit → matches a window iff `same video_id AND same page`
- video hit → matches a window iff `same video_id AND window is not a paper window AND
  abs(w.t - h.t) <= FUSION_WINDOW_S` (the existing condition, plus the paper-window exclusion)

**Rationale**: FR-020/SC-009 demand that a library with no papers returns *identical citations in
identical order*. The strongest way to guarantee that is for the video code path to be literally
the same expression it is today, reached whenever no paper hit is present. A conditional guard
gives that; a rewrite does not.

`FUSION_WINDOW_S` is not consulted for papers at all, which is the direct fix for the collapse the
spec predicts: paper chunks carry no `t_start`/`ms`, so under today's code every chunk of a paper
lands at `t = 0.0`, falls inside one 15-second window, and yields exactly one citation for the
whole document — the "pre-existing behaviour … reproducible before the change" that SC-003 asks to
be demonstrated first.

**Alternatives considered**:

- **Generalize both kinds into a `_window_key(hit)` function.** Cleaner-looking, and rejected: it
  rewrites the video predicate that no requirement asks to change, trading a real SC-009 risk for
  aesthetics. Principle II.
- **Give paper chunks synthetic timestamps (`t = page * 1000`) so the existing window logic
  separates pages.** Rejected as a lie in the data model: a `t_start` that is not a time would
  leak into the citation shape, and any future change to `FUSION_WINDOW_S` would silently start
  merging adjacent pages.
- **A separate fusion pass for papers, merged at the end.** That is the "third fusion branch"
  C-003/FR-009 explicitly forbids.

---

## R-005 — Per-paper citation cap placement

**Decision**: A module constant `MAX_CITATIONS_PER_PAPER = 3` in `src/rag/search.py`, applied to
the sorted window list *after* the RRF sort and *before* the `[:k]` trim, counting only windows
whose kind is `paper`.

**Rationale**: Applying it after sorting means the 3 that survive are the paper's 3 *best* pages,
and the freed slots naturally fall through to the next-ranked evidence of any kind — which is
literally what FR-015a specifies and what makes SC-005 (paper + video both cited, even when the
paper matches on more than 3 pages) achievable. Applying it before the sort, or as a per-branch
`top_k`, would cap arbitrary pages instead of the best ones. The cap is deliberately not applied
to videos: FR-015a says so explicitly, and doing so would change how many moments an existing
video contributes, breaking SC-009.

**Why a constant and not a config knob**: FR-015a — "a fixed rule, not a configurable knob".
Constitution Principle I independently forbids adding an unrequested knob, and a knob would
additionally mean a `.env.example` entry that invites re-tuning of a rule the spec fixed on
purpose.

---

## R-006 — Statuses, and what `ENABLE_TRANSCRIPT=false` means for papers

**Decision**: Papers traverse `pending → queued → fetching → embedding → indexed | skipped |
failed`, reusing existing values verbatim (FR-004a). `sampling` is simply never visited by a
paper. `INFLIGHT_STATUSES` is not modified, so FR-024 holds with no code change: `fetching` and
`embedding` are already counted, therefore a paper always occupies capacity.

`ENABLE_TRANSCRIPT=false` disables the text branch in `retrieve()`, which makes papers
unsearchable. Papers are still *indexed* in that configuration (the ingest path does not read the
flag) — but nothing retrieves them. Per the spec's edge case this must be stated rather than
silently produce empty results, so the fix is documentation: a comment on the `ENABLE_TRANSCRIPT`
block in `src/config.py` and the matching line in `.env.example` noting that papers depend on it.
This is the only change to either file and adds no knob.

**Alternative considered**: refusing paper registration when `ENABLE_TRANSCRIPT=false`. Rejected —
it adds a failure mode no requirement asks for, and the flag is read at process start, so the API
and worker could legitimately disagree about it.

---

## R-007 — Paper identity, title derivation, and duplicate detection

**Decision**:

- **Id**: server-minted `pp_<uuid4-hex-10>`, matching the existing `yt_` / `up_` prefix convention.
  Never derived from the URL — two tenants registering the same URL must get separate rows.
- **`source`** (arrival mode, C-002): `"pdf_url"`. Distinct from `youtube` and `upload`, and named
  for how the bytes arrive so that a future `pdf_upload` mode slots in with no schema change.
- **`source_hash`**: SHA-256 of the fetched bytes, computed in the fetch stage — exactly what the
  upload path does. `db.find_duplicate(user_id, source_hash, exclude_id)` then works unmodified,
  satisfying "duplicate registration is recognized rather than indexed twice" with zero new code.
  It is deliberately *not* the URL: the same paper served from two mirrors is one document.
- **Title** (FR-001a), resolved in order and only when the operator supplied none: PDF metadata
  `/Title` (rejected if blank or obviously a filename artefact) → the first non-empty line of page
  1 → the URL's filename stem. An operator-supplied title always wins.

  The page-1 fallback is not a bare "first non-empty line": most real academic PDFs open page 1
  with a venue banner or legal footnote, not the title (11/12 well-known arXiv papers had no
  `/Title` metadata, so this fallback is the path that actually runs). A junk-line filter, a
  continuation-line joiner (up to 3 lines, while the accumulated text looks unfinished), and a
  de-hyphenation pass raised measured accuracy from 3/12 exact to **10/12 exact, 11/12
  correct-prefix** across `AN IMAGE IS WORTH 16X16 WORDS`, `Attention Is All You Need`,
  `Generative Adversarial Nets`, `BERT`, `ResNet`, `ADAM`, `LoRA`, `Chinchilla`,
  `Chain-of-Thought`, `Llama 2`, `Whisper`, and `CLIP`. Implemented in
  `_title_from_first_page()` in `src/ingest/paper.py`.

  Residual limitations, documented rather than chased further (font/layout analysis would recover
  12/12 but was rejected as disproportionate to this heuristic's scope):
  - **Multi-line legal boilerplate**: only the first line is matched against the junk regex; a
    continuation line of the same boilerplate block can still be picked (this is why "Attention Is
    All You Need" landed on a permissions-footnote line in one rendering). A "skip the whole junk
    block until a blank line" variant was tried and made things worse (10/12 → 8/12) because
    `extract_text()` doesn't reliably emit blank lines between blocks — not worth retrying.
  - **Occasional truncation** when a title's first line ends on a word the continuation regex
    doesn't flag (e.g. "Chain-of-Thought ... Reasoning" loses "in Large Language Models") — correct
    prefix, incomplete tail.
  - **Small-caps spacing artifacts** (`"ADAM: A M ETHOD"`, `"L OW-R ANK"`) — an artifact of how
    `pypdf` emits small-caps glyph runs; cosmetic, and fixing it needs font-level analysis.

**Implementation note that is easy to get wrong**: `db.set_status(...)` writes
`title = COALESCE(%s, title)`, so passing a derived title *overwrites* an operator-supplied one —
the opposite of FR-001a. The worker must therefore read the row and pass the derived title **only
when `row["title"]` is empty**. Flagged here because the guard lives in the caller, not in the SQL,
and its absence would fail silently (the paper still indexes, just under the wrong title).

---

## R-008 — Prefect flow shape: branch inside `ms-ingest-video` vs. a new deployment

**Decision**: Branch inside the existing `ms-ingest-video` flow on `row["kind"]`, adding a single
`t_ingest_paper` task. No new flow, no new deployment, no change to `src/jobs.py`,
`src/worker.py`, or `src/dispatcher.py`.

**Rationale**: A second deployment would require `jobs.enqueue_video` to choose a deployment name,
which means the dispatcher must know each row's kind, which means `wfq_claim` must return it — a
change to the exact fair-scheduling code C-001 exists to keep untouched. The branch keeps that
code ignorant of kind, which is why Story 3 needs no implementation at all.

**Accepted cost**: the flow keeps the name `ms-ingest-video` while also ingesting papers. This is
the same accepted cost as C-001's `ms_videos` table name, for the same reason, and renaming it
would orphan the deployment registered in Prefect Cloud.

---

## Resolved-unknowns summary

| # | Unknown | Resolution |
|---|---|---|
| R-001 | PDF library | `pypdf` (BSD, pure-Python, per-page API, cheap page count) |
| R-002 | HTTP fetch | stdlib `urllib.request`, streamed; content-type + `%PDF-` magic-byte check |
| R-003 | Chunking | within-page, ~1000 chars, no overlap, no cross-page passages |
| R-004 | Fusion | conditional window predicate; video predicate untouched |
| R-005 | Per-paper cap | constant `MAX_CITATIONS_PER_PAPER = 3`, applied post-sort, pre-trim |
| R-006 | Statuses / flag | existing statuses verbatim; `ENABLE_TRANSCRIPT` dependency documented |
| R-007 | Identity/title | `pp_<uuid>`, `source="pdf_url"`, SHA-256 of bytes, title only if absent |
| R-008 | Flow shape | branch inside the existing flow; dispatcher and jobs untouched |

No unknowns remain. Proceed to Phase 1.
