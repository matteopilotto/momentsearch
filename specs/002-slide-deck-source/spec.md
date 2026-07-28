# Feature Specification: Slide Decks as a Third Source Type

**Feature Branch**: `feat/slide-deck-source`

**Created**: 2026-07-28

**Status**: Draft

**Input**: User description: "Add slide decks as a third source type, alongside videos and PDF papers. An operator holding the admin token registers a deck — PDF or PPTX, either by http(s) URL or by uploading the file through the existing presign flow — and gets an immediate acknowledgment with a `pending` status; nothing is fetched, converted, or parsed while the caller waits. A queue worker then splits the deck into slides and indexes every slide twice: its extracted text goes into the text collection, and a rendered image of the slide goes into the visual collection, so a slide is findable both by what it says and by what it looks like. Slides that carry little or no extractable text are additionally described by the vision LLM, best-effort. Afterwards a user asks one question and gets a single answer whose citations may mix a video timestamp, a paper page, and a deck slide — each deck citation naming the real slide number the retrieved evidence came from, showing that slide as its thumbnail, and linking to the deck at that slide. Success means: register a deck, poll it to `indexed`, ask a question, and get back a citation labelled by slide number that came from retrieval and was never invented — with a video citation and a paper citation ranked alongside it in the same answer."

## Pre-Decided Constraints *(binding — not to be re-opened)*

These were decided before this spec was written. They are recorded here as constraints, with the
rationale that produced them, so downstream planning does not relitigate them. They extend, and
never contradict, feature 001's constraints C-001…C-005.

- **D-001 — A deck is a third `kind` value on the existing `ms_videos` manifest**
  (`'video' | 'paper' | 'deck'`), extending 001's C-001. No documents table, no parallel manifest.
  **Rationale**: fair scheduling, the citation metadata join, and cleanup all key off that one
  table. The same fair-scheduling, citation-metadata-join, and cleanup paths MUST serve decks with
  no duplication. **Accepted cost**: deck rows carry video-shaped column names; renaming stays out
  of scope.
- **D-002 — `kind` stays distinct from arrival mode** (001's C-002). A URL-registered deck records
  the same remote-fetch arrival mode a URL-registered paper already uses; an uploaded deck records
  the existing upload arrival mode. No new arrival-mode value is introduced and none is renamed.
- **D-003 — Both existing collections, no third one.** Slide text chunks go into the existing text
  collection (where transcript and paper chunks already live); rendered slide images go into the
  existing visual collection (where video keyframes already live). Both point kinds carry
  `kind: "deck"` and the slide number. This introduces no third retrieval branch, no third search
  call, and no third confidence threshold. Collections stay split by modality, never by source type
  (001's C-004). The join between a slide's two points is the `(item id, slide)` pair carried
  identically in both payloads and reconstructed at query time during fusion — no cross-collection
  reference, foreign key, or shared point id is introduced, and no new payload index is needed,
  since neither field is ever filtered on.
- **D-004 — One internal representation.** A PPTX deck is normalized to PDF at the start of the
  deck flow; everything downstream (split into slides → extract text → render slide image →
  caption → embed → index) is a single path serving both input formats. No format-conditional
  branching past normalization. **Accepted cost**: the worker environment needs a converter, and a
  deck whose conversion is unavailable or fails MUST end `failed` with a reason naming that cause —
  never silently indexed as text-only. **Consequence, accepted**: PPTX speaker notes are not
  indexed in v1, because they are not part of the slide a viewer sees.
- **D-005 — Slide captioning is best-effort and never required.** It follows the transcript
  branch's precedent exactly: it needs a configured LLM (server-wide or tenant), it MUST never fail
  the flow, and a deck MUST be fully indexed, retrievable, and citable with no LLM or embeddings
  API key configured at all — retrieval stays keyless (constitution Principle III). Only slides
  whose extracted text is sparse are captioned, and the number of captioned slides per deck is
  bounded by a fixed constant of the system, not a new environment knob.
- **D-006 — A caption must never masquerade as slide text.** Caption text is indexed as part of the
  slide's text evidence, but wherever that evidence is shown to a user or handed to the answering
  model it MUST be distinguishable from text actually printed on the slide, so a machine
  description is never presented as a verbatim quote from the deck.
- **D-007 — A deck's locator is its slide number** (physical slide order counting from 1),
  distinct from a paper's `page`. Fusion MUST group hits by `(item, slide)` for **both** branches —
  the seconds-based proximity window is as meaningless for a deck as it is for a paper, and the
  visual branch now receives hits with no time at all. The existing paper-specific bucketing and
  citation-building special case MUST be generalized into one kind-aware rule rather than gaining a
  parallel deck branch (constitution II).
- **D-008 — The per-item citation cap covers decks.** The fixed cap that stops one paper from
  occupying the whole citation budget (001's FR-015a, at most 3) applies to a deck too, as one
  shared rule for document-kind items. Videos stay uncapped, preserving 001's no-regression
  guarantee. A 200-slide deck MUST NOT crowd every other source out of an answer.
- **D-009 — A deck slide does NOT earn the cross-modal agreement boost, even though it produces
  both an image hit and a text hit.** This is a deliberate, permanent decision, not an oversight.
  The boost means *independent corroboration* — two separate signals pointing at the same place
  (001's FR-021). A slide's rendered image and its extracted text are one artifact observed twice,
  so multiplying would double-count a single signal and let any deck outrank genuinely corroborated
  video moments. A slide is scored as the sum of its best hit per branch, with no multiplier.
- **D-010 — An image-only deck must still index and still be searchable.** Zero extractable text is
  a normal outcome for a deck, carried by the visual branch (and by captions where an LLM is
  configured). This deliberately diverges from a paper, which fails when it yields no text. A deck
  fails only when it cannot be fetched, converted, or rendered at all, or yields zero slides.
- **D-011 — No new API surface and no new status value.** Decks register, list, poll, retry, and
  delete through the existing video/paper write-path and status endpoints, under the existing
  Bearer admin token and tenant header (001's C-005); uploaded decks arrive through the existing
  presign → PUT → register flow, with the server always choosing the storage key and re-verifying
  it at registration. Decks reuse the existing in-progress status vocabulary verbatim (001's
  FR-004a), so the in-flight ceiling and every status consumer need no change.
- **D-012 — Slide ceiling is a fixed constant** (500 slides), checked before anything is indexed,
  with a limit-exceeded reason. Not configurable, no new knob.
- **D-013 — A deck writes durable per-slide images, unlike a paper.** Rendered slide images live
  under the tenant's existing per-item image prefix so citation thumbnails work with no new serving
  path, and a slide's image MUST be addressable from its slide number alone — so a citation can
  show the right slide without depending on the image branch having retrieved it (D-015). Deleting
  a deck MUST purge those images and its uploaded object along with its manifest row and every
  indexed point in both collections.
- **D-014 — Byte retention follows arrival mode.** An uploaded deck's file stays in object storage
  (existing upload behaviour, so its citations can link to the stored object); a URL-registered
  deck's bytes are worker scratch, hashed for duplicate detection and discarded (mirroring 001's
  FR-027, whose citations link the origin URL).
- **D-015 — Branch agreement is discovered, never hydrated.** A slide's image evidence and its text
  evidence are combined into one citation only when *both* branches independently retrieved that
  slide; no post-fusion lookup back-fills a missing slot. A slide retrieved by its image alone is
  cited with the image and no excerpt; a slide retrieved by its text alone is cited with the
  excerpt and — because a slide's image is addressable from its slide number alone (D-013) — still
  with its correct thumbnail. **Rationale**: every excerpt a user sees stays something retrieval
  actually matched rather than something fetched afterwards to pad a citation, and the
  latency-critical read path gains no extra round trip. This is also existing behaviour, not a deck
  concession: a video keyframe retrieved without its overlapping transcript chunk is already cited
  without an excerpt.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Register a deck of either format and watch it become searchable (Priority: P1)

An operator holding the admin token registers a slide deck. They can either give an `http(s)` URL
pointing at the file, or upload the file through the same presign → PUT → register flow already
used for video uploads. Either way the request is acknowledged immediately with a `pending`
status — nothing is fetched, converted, or parsed while the caller waits. A background worker later
obtains the file, normalizes a PPTX to the single internal representation, splits the deck into
slides, extracts each slide's text, renders each slide as an image, indexes both, and marks the
item searchable. The operator polls the same status endpoint they already use for videos and
papers.

**Why this priority**: Nothing else in the feature can be demonstrated until a deck of either
format can be admitted and reach a searchable state. This story alone is a viable slice: it proves
decks are first-class manifest items with observable status and format parity.

**Independent Test**: Register one PDF deck by URL and one PPTX deck by upload, confirm both
acknowledgments carry `pending` and return without waiting for any fetch or conversion, then poll
both until each reports `indexed` with a recorded slide count.

**Acceptance Scenarios**:

1. **Given** a valid admin token and a reachable deck URL, **When** the operator registers it as a
   deck, **Then** the response is an acceptance acknowledgment carrying the item id and status
   `pending`, returned without the file being fetched, converted, or parsed first.
2. **Given** a valid admin token, **When** the operator uploads a deck file through the existing
   presign → PUT → register flow, **Then** the storage location was chosen by the server, the
   registration re-verifies the key prefix and the stored object, and the acknowledgment carries
   `pending`.
3. **Given** a registration request with a missing or wrong Bearer token, **When** it is submitted,
   **Then** it is rejected as unauthorized and no manifest row is created.
4. **Given** a registered deck, **When** the operator polls its status, **Then** the item is
   reported through the same lifecycle vocabulary as videos and papers (`pending` → in-progress
   states → `indexed`), from the same status endpoint, with the same fields plus its kind — and no
   status value the caller has not seen before.
5. **Given** an indexed deck, **When** the operator lists their items, **Then** the deck appears in
   the same listing as their videos and papers and is identifiable as a deck.
6. **Given** a deck whose fetch, conversion, or rendering fails, **When** the worker gives up,
   **Then** the item is reported as `failed` with a human-readable reason naming that specific
   cause, and the operator can retry it through the same retry action used for videos and papers.
7. **Given** an indexed deck, **When** the operator deletes it, **Then** its manifest row, every
   indexed point in **both** collections, all of its rendered slide images, and (for an uploaded
   deck) its stored file are purged, and it no longer appears in any answer.
8. **Given** a PDF deck and a PPTX deck carrying the same content, **When** both are indexed and
   the same question is asked, **Then** both produce the same citation shape and equivalent
   retrieval behaviour — the input format is invisible downstream.

---

### User Story 2 - Ask one question, get one answer citing a video, a paper, and a deck slide (Priority: P1)

A user asks a single question against a library holding all three source types. Retrieval considers
video moments, paper passages, and deck slides together — there is no query routing and no
user-visible source-type switch. The answer comes back with numbered citations: each video citation
carries its timestamp, each paper citation its page, and each deck citation the slide number of the
evidence that was actually retrieved, together with that slide's image as its thumbnail and a link
that opens the deck at that slide. When the answer appears on several well-separated slides of one
deck, the user gets several distinct slide citations from that deck.

**Why this priority**: This is the outcome the feature exists for, and it is where the accepted
consequences (slide-distinct citations, no fabricated time, grounded locators, mixed-source
answers) become observable. It is co-P1 with Story 1 because a deck that indexes but retrieves as
one collapsed, mislabelled citation is not a usable feature.

**Independent Test**: With one deck, one paper, and one video indexed, ask a question all three
cover; confirm one answer returns citations from all three, each labelled with the locator its kind
demands. Separately, with a deck whose answer material appears on at least three well-separated
slides, confirm at least three citations naming different, correct slide numbers come back.

**Acceptance Scenarios**:

1. **Given** an indexed deck whose answer material appears on slides 3, 12, and 27, **When** the
   user asks a question covering that material, **Then** at least three distinct citations are
   returned from that deck, naming slides 3, 12, and 27 respectively — not one collapsed citation.
2. **Given** two hits retrieved from the *same* slide of one deck (whether from the same branch or
   from both branches), **When** citations are built, **Then** they are presented as **one**
   citation for that slide rather than duplicates.
3. **Given** a citation returned from a deck, **When** its slide number is compared against the
   slide the retrieved evidence came from, **Then** they match exactly for every deck citation
   returned.
4. **Given** an answer written by the answering model, **When** it references a deck, **Then** every
   slide number the user sees originates from a retrieved point; the model is never the source of a
   slide number, and references to citation numbers that were not returned are stripped before the
   user sees them.
5. **Given** a deck citation, **When** it is displayed, **Then** it is labelled by slide number and
   deck title and does **not** display a playback timestamp, `00:00`, or a media playback URL.
6. **Given** deck evidence handed to the answering model, **When** the prompt is composed, **Then**
   the evidence is labelled by slide number and deck title rather than by any time.
7. **Given** a library containing a video, a paper, and a deck, **When** the user asks one question
   all three cover, **Then** a single answer is returned citing all three, ranked together, each
   with the locator its kind demands.
8. **Given** a deck matching strongly on more than three slides alongside other relevant items,
   **When** citations are built, **Then** at most **3** citations come from that one deck and the
   remaining slots pass to the next-ranked evidence from any other item of any kind.
9. **Given** a URL-registered deck, **When** the user opens a deck citation, **Then** the link opens
   the deck at the cited slide; **Given** an uploaded deck, **Then** the link opens the stored
   object.
10. **Given** a library containing only videos and papers and no decks, **When** the user asks the
    questions they asked before this feature existed, **Then** the returned citations are identical
    in content and in order — no regression to the video or paper paths.

---

### User Story 3 - A slide is found by what it looks like as well as by what it says (Priority: P2)

A user asks about something that appears on a slide as a diagram, chart, or screenshot with little
or no accompanying text. The slide is still retrievable, because every slide was indexed as an
image as well as text. Where an answering model is configured, sparse-text slides also carry a
machine description that makes them findable by their content — a description that is always
presented as such, never as words printed on the slide. Where no model key is configured at all,
the deck still indexes, still retrieves, and still cites.

**Why this priority**: This is what makes a deck a genuinely multimodal source rather than a worse
paper, and it is where the keyless-retrieval and caption-honesty guarantees become observable. The
feature is demonstrable without it, so it ranks below the two P1 stories.

**Independent Test**: Index an image-heavy deck whose slides carry almost no text; confirm it
reaches `indexed` (not `failed`), and that a question about a slide's visual content returns that
slide as a citation. Repeat with no LLM or embeddings API key configured and confirm the deck still
indexes, retrieves, and cites — with no caption present.

**Acceptance Scenarios**:

1. **Given** a deck whose slides yield zero extractable text, **When** it is ingested, **Then** it
   reaches `indexed` with its slides retrievable through the image branch — it does **not** fail
   the way a text-free paper does.
2. **Given** no LLM or embeddings API key configured anywhere, **When** a deck is ingested and then
   queried, **Then** the deck indexes, retrieves, and produces citations; no slide is captioned and
   no step fails because a key is absent.
3. **Given** a configured answering model and a deck with both text-rich and sparse-text slides,
   **When** it is ingested, **Then** only sparse-text slides are captioned, the number of captioned
   slides per deck does not exceed the system's fixed bound, and a captioning failure leaves the
   deck fully indexed rather than failing the flow.
4. **Given** a citation whose text evidence came from a caption, **When** it is shown to the user or
   handed to the answering model, **Then** it is marked as a machine description and is never
   presented as a verbatim quote of text printed on the slide.
5. **Given** a slide retrieved by the **text branch only**, **When** its citation is built, **Then**
   it shows the excerpt **and** that slide's correct thumbnail — never an empty preview, never a
   placeholder, never another slide's image.
6. **Given** a slide retrieved by the **image branch only**, **When** its citation is built,
   **Then** it shows that slide's image with no excerpt, and reads correctly without one — no
   post-fusion lookup back-fills an excerpt.
7. **Given** a slide retrieved by **both** branches, **When** it is scored, **Then** its score is
   the sum of its best hit per branch with **no** cross-modal multiplier applied.

---

### User Story 4 - Decks queue fairly alongside other tenants' work (Priority: P2)

One tenant registers a batch of decks at once. Another tenant registers a single video a moment
later. The second tenant's video does not wait behind the entire batch: work is admitted in
round-robin order across tenants exactly as it is today, and the number of items occupying
processing capacity at once never exceeds the configured ceiling.

**Why this priority**: Fair scheduling already exists and is the stated reason decks reuse the
shared manifest (D-001). It must be shown to still hold with a third, heavier item type flowing
through the same queue — but the feature is demonstrable without it.

**Independent Test**: With the processing ceiling set low, have tenant A register 20 decks and
tenant B register 1 video immediately after; observe that B's video is admitted within the first
scheduling rounds rather than after all 20 decks, and that simultaneously in-progress items never
exceed the ceiling.

**Acceptance Scenarios**:

1. **Given** tenant A has 20 decks pending and tenant B has 1 video pending, **When** the scheduler
   admits work, **Then** B's video is admitted in an early round rather than after all of A's decks
   complete.
2. **Given** a mixed backlog of decks, papers, and videos, **When** the scheduler runs repeatedly,
   **Then** the number of items in a processing state never exceeds the configured maximum — every
   in-progress deck state counts toward that ceiling exactly as video and paper states do.
3. **Given** a deck in a processing state, **When** capacity is calculated, **Then** the deck is
   counted as occupying capacity; it is never invisible to the ceiling calculation.
4. **Given** a deck whose dispatch to the queue fails, **When** the next scheduling round runs,
   **Then** the deck returns to `pending` and is re-admitted, rather than being lost or
   double-admitted.
5. **Given** two schedulers running concurrently, **When** they claim pending decks, **Then** each
   deck is handed out exactly once.

---

### Edge Cases

- **Unreachable source** (404, redirect loop, network failure, paywall interstitial): reported as
  `failed` with that reason, retryable, no partial index and no orphaned slide images left behind.
- **Wrong or unsupported file type** (an HTML page, an image, a document that is neither PDF nor
  PPTX): reported as `failed` with a reason naming the unsupported type.
- **Encrypted, password-protected, or otherwise unreadable document**: reported as `failed` with
  that reason.
- **Conversion unavailable or failing** for a PPTX: reported as `failed` with a reason naming the
  conversion cause. It MUST NOT fall back to indexing the deck as text-only (D-004).
- **Zero slides** (empty document): reported as `failed`, not indexed.
- **Deck exceeding 500 slides**: rejected with a limit-exceeded reason **before anything is
  indexed** (D-012) — never partially indexed.
- **Image-only deck with zero extractable text**: indexed normally through the image branch and
  captions where available (D-010) — the opposite of a paper's behaviour, deliberately.
- **A single slide whose text extraction fails while others succeed**: the deck still indexes; that
  slide is carried by its image (and caption, if produced), never dropped from the slide sequence.
- **Slide rendering fails for one slide**: that slide has no image evidence and no thumbnail source;
  since a citation may not show a placeholder or another slide's image (D-015), the slide MUST NOT
  be cited with a wrong or empty image. A deck where **no** slide can be rendered fails outright.
- **Captioning unavailable** (no model configured, model errors, rate limit): the deck indexes
  uncaptioned; the flow never fails (D-005).
- **Printed slide numbers differ from physical order** (title slide unnumbered, section dividers,
  hidden slides): the cited slide refers to physical slide position counting from 1, stated
  consistently wherever slides are shown.
- **Duplicate registration**: re-registering the same deck for the same tenant is recognized the
  way duplicate videos and papers are, rather than indexed twice.
- **Re-running ingest for the same deck**: a second run overwrites its previous points in **both**
  collections and its previous slide images rather than accumulating duplicates.
- **Deck deleted while its answer is being composed**: the answer degrades to the citations still
  available; no stale slide may resurface in a later answer, and no purged slide image may be
  served.
- **Existing rows created before this feature**: continue to behave exactly as before with no
  operator action required.
- **Text retrieval disabled**: a deck remains retrievable through its image branch — unlike a
  paper, a deck does not become invisible in that configuration.

## Requirements *(mandatory)*

### Registration and lifecycle

- **FR-001**: The system MUST let an operator register a slide deck through the same registration
  entry point used for videos and papers, authenticated by the existing Bearer admin token and
  tenant-scoped by the existing tenant header. No new admin route family, module, or status
  endpoint is introduced (D-011).
- **FR-002**: A deck MUST be registrable **either** by `http(s)` URL **or** by uploading the file
  through the existing presign → PUT → register flow. The server MUST choose the storage key, never
  the client, and registration MUST re-verify the key prefix and the stored object.
- **FR-003**: Registration MUST be acknowledged immediately with a `pending` status and MUST NOT
  fetch, convert, render, or parse the deck inside the request. Acknowledgment latency MUST NOT
  scale with deck size or slide count.
- **FR-004**: Every registered item MUST record its kind (`video` | `paper` | `deck`), stored
  separately from how its bytes arrive (D-001, D-002). A URL-registered deck MUST record the same
  remote-fetch arrival mode a URL-registered paper uses; an uploaded deck MUST record the existing
  upload arrival mode. No arrival-mode value is added or renamed.
- **FR-005**: Items created before this feature MUST behave exactly as they did, with no operator
  action.
- **FR-006**: Decks MUST progress through the same lifecycle vocabulary as videos and papers
  (`pending` → in-progress → `indexed` / `skipped` / `failed`) and MUST be observable through the
  same status and listing endpoints, with kind exposed so a caller can tell them apart.
- **FR-007**: Decks MUST reuse the **existing** in-progress status values verbatim. This feature
  MUST NOT introduce a new status value, so the in-flight ceiling and every status consumer need no
  change (D-011).
- **FR-008**: A deck MUST have a displayable title by the time it is citable. A title MAY be
  supplied at registration but MUST NOT be required; when none is supplied the worker MUST derive
  one from the document's metadata or its first slide, falling back to the filename in the URL or
  storage key. An operator-supplied title MUST NOT be overwritten.
- **FR-009**: Decks MUST support the same retry and delete actions as videos and papers. Deleting a
  deck MUST purge, for that tenant: its manifest row, every indexed point in **both** collections,
  every rendered slide image, and (for an uploaded deck) its stored file (D-013).
- **FR-010**: A failed deck MUST report a human-readable reason distinguishing at least:
  unreachable source, wrong/unsupported file type, encrypted or unreadable document, conversion
  unavailable or failed, zero slides, and slide-limit exceeded.
- **FR-011**: A deck of more than **500 slides** MUST be rejected with a limit-exceeded reason
  before anything is indexed. The ceiling is a fixed constant of the system, NOT a configurable
  setting: no environment knob is introduced for it (D-012).
- **FR-012**: No failure may leave an item in a non-terminal state, and no item may be reported
  `indexed` with zero indexed points.

### Conversion, slicing, and indexing

- **FR-013**: A background worker — never the request-handling process — MUST obtain the deck,
  normalize it, split it into slides, extract each slide's text, render each slide's image, embed
  both, and index them for the registering tenant.
- **FR-014**: A PPTX deck MUST be normalized to the single internal representation at the start of
  the deck flow; every downstream step MUST be one path serving both input formats, with no
  format-conditional branching past normalization (D-004).
- **FR-015**: When conversion is unavailable or fails, the deck MUST end `failed` with a reason
  naming that cause. It MUST NOT be silently indexed as text-only.
- **FR-016**: Every slide MUST be indexed twice: its extracted text into the existing text
  collection, and its rendered image into the existing visual collection (D-003). No third
  collection, retrieval branch, search call, or confidence threshold is introduced.
- **FR-017**: Both point kinds MUST carry `kind: "deck"`, the tenant, the item id, and the **slide
  number**, so that the slide shown in any citation is read from retrieval output and is never
  produced by the answering model. The `(item id, slide)` pair MUST be carried identically in both
  payloads and is the only join between a slide's two points; no cross-collection reference,
  foreign key, shared point id, or new payload index is introduced (D-003).
- **FR-018**: Re-indexing the same deck MUST overwrite its previous points in **both** collections
  and its previous slide images rather than accumulate duplicates.
- **FR-019**: Rendered slide images MUST be written durably under the tenant's existing per-item
  image prefix, and a slide's image MUST be addressable from its slide number alone — without
  consulting any retrieved point (D-013).
- **FR-020**: Deck indexing and retrieval MUST NOT require any third-party API key. A deck MUST be
  fully indexed, retrievable, and citable with no LLM or embeddings key configured at all
  (constitution Principle III, D-005).
- **FR-021**: A deck that yields zero extractable text MUST still index and remain searchable
  through its image branch; a deck fails only when it cannot be fetched, converted, or rendered at
  all, or yields zero slides (D-010).
- **FR-022**: An uploaded deck's file MUST remain in object storage; a URL-registered deck's bytes
  MUST be worker scratch — hashed for duplicate detection and discarded (D-014).

### Slide captioning

- **FR-023**: Slide captioning MUST be best-effort: it requires a configured answering model
  (server-wide or tenant), MUST never fail the ingest flow, and its absence MUST NOT change whether
  a deck reaches `indexed` (D-005).
- **FR-024**: Only slides whose extracted text is sparse MUST be captioned, and the number of
  captioned slides per deck MUST be bounded by a fixed constant of the system, not a new
  environment knob.
- **FR-025**: Caption text MAY be indexed as part of a slide's text evidence, but wherever that
  evidence is shown to a user or handed to the answering model it MUST be distinguishable from text
  actually printed on the slide, so a machine description is never presented as a verbatim quote
  from the deck (D-006).

### Retrieval, fusion, and citations

- **FR-026**: One question MUST retrieve video moments, paper passages, and deck slides together in
  a single answer, with no query routing and no user-visible source-type switch.
- **FR-027**: Fusion MUST group deck hits by `(item, slide)` for **both** branches, never by the
  seconds-based proximity window used for video moments. Hits on different slides of the same deck
  MUST produce different citations; hits on the same slide — from either or both branches — MUST
  collapse into one (D-007).
- **FR-028**: The existing paper-specific bucketing and citation-building special case MUST be
  generalized into **one kind-aware rule** covering videos, papers, and decks, rather than gaining a
  parallel deck branch (constitution Principle II).
- **FR-029**: The visual branch MUST tolerate hits carrying no time at all; nothing in fusion,
  citation building, or display may assume every image hit has a timestamp.
- **FR-030**: The number of distinct citations returned for one deck MUST be able to exceed one,
  subject to the overall citation limit and to the per-item cap in FR-031.
- **FR-031**: At most **3** citations from any one deck are returned for a question; slots beyond
  that cap MUST pass to the next-ranked evidence from any other item, of any kind. This is the same
  fixed cap papers already carry (001's FR-015a), applied as **one shared rule for document-kind
  items**. It MUST NOT be extended to videos, which stay uncapped, preserving 001's no-regression
  guarantee (D-008).
- **FR-032**: **Decision — a deck slide does NOT earn the cross-modal agreement boost, even when
  both branches retrieve it.** A slide's rendered image and its extracted text are one artifact
  observed twice, not independent corroboration; multiplying would double-count a single signal and
  let any deck outrank genuinely corroborated video moments. A slide MUST be scored as the **sum of
  its best hit per branch, with no multiplier** (D-009). This is a deliberate, permanent decision;
  re-tuning the boost or the branch thresholds is out of scope.
- **FR-033**: A slide's image evidence and text evidence MUST be combined into one citation only
  when both branches independently retrieved that slide. No post-fusion lookup may back-fill a
  missing excerpt or a missing image hit (D-015).
- **FR-034**: A deck citation MUST expose its slide number, the deck's title, that slide's image as
  its thumbnail, and a link — to the origin URL opened at the cited slide for a URL-registered deck,
  or to the stored object for an uploaded deck. It MUST NOT expose a playback timestamp, `00:00`, or
  a media playback URL.
- **FR-035**: A deck citation MUST show the correct slide's thumbnail even when only the text branch
  retrieved that slide, and MUST read correctly with no excerpt when only the image branch retrieved
  it. Neither case may render an empty preview, a placeholder standing in for a slide that exists,
  or a thumbnail belonging to a different slide.
- **FR-036**: The evidence handed to the answering model MUST label deck evidence by slide number
  and deck title rather than by any time, so a deck is never presented to the model as occurring at
  a timestamp.
- **FR-037**: Every slide number a user sees MUST originate from a retrieved point; the answering
  model MUST never be the source of one. Citation references in the generated answer MUST continue
  to be validated against the citations actually returned, and any invented reference MUST be
  removed before the user sees it.
- **FR-038**: A library containing only decks MUST be able to produce a grounded answer rather than
  always abstaining; the existing abstention rule (abstain only when neither branch has any
  sufficiently relevant evidence) MUST continue to apply unchanged.
- **FR-039**: Retrieval behaviour for libraries containing no decks MUST be unchanged: the same
  question MUST return the same citations in the same order as before, the visual branch's existing
  time-window bucketing for video moments MUST be unchanged, and papers MUST behave exactly as
  feature 001 specified.

### Fair scheduling

- **FR-040**: Decks MUST be admitted to processing by the same fair round-robin scheduler as videos
  and papers. A tenant registering many decks MUST NOT delay another tenant's single video beyond
  the normal round-robin position.
- **FR-041**: Every in-progress deck state MUST count toward the in-flight capacity ceiling. Because
  decks introduce no new status value (FR-007), the set of statuses the ceiling counts MUST remain
  unchanged.
- **FR-042**: Claiming a pending deck for processing MUST be atomic, so concurrent schedulers hand
  out each deck exactly once.

### Tenancy

- **FR-043**: Every deck manifest row, every indexed deck point in both collections, and every
  rendered slide image MUST be tenant-tagged under the tenant's namespace, and every search, index,
  upsert, and delete over decks MUST be tenant-filtered. A tenant MUST never receive a citation
  from, or an image belonging to, another tenant's deck.

### Key Entities

- **Source Item** *(extended)*: one registered thing a tenant can search — a video, a paper, or a
  deck. Holds its id, tenant, **kind** (`video` | `paper` | `deck`), arrival mode, title, lifecycle
  status, error reason, progress, attempt count, and indexed-unit count. All three kinds share this
  record (D-001).
- **Deck Slide Passage**: an indexed, slide-attributed chunk of a slide's text — extracted slide
  text and, where produced, its machine description marked as such. Holds its tenant, item id,
  **slide number**, kind marker, text, and embedding version. Lives in the existing text collection
  alongside transcript and paper passages (D-003).
- **Deck Slide Image**: an indexed image vector of a rendered slide. Holds its tenant, item id,
  **slide number**, kind marker, and embedding version, and points at a durable rendered image
  addressable from the slide number alone (D-013). Lives in the existing visual collection
  alongside video keyframes, and carries **no** timestamp.
- **Paper Passage** *(existing)*: page-attributed text chunk of a paper.
- **Transcript Passage** *(existing)*: time-attributed text chunk of a video's captions.
- **Frame Moment** *(existing)*: image-embedded video keyframe with a timestamp.
- **Citation** *(extended)*: one numbered piece of evidence. Anchored by *time* for videos, *page*
  for papers, and *slide* for decks, carrying the item's title, a link to the source, its score, and
  the evidence text and/or image behind it.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Registering a deck — by URL or by upload, PDF or PPTX — is acknowledged in under 1
  second regardless of deck size, and no conversion, rendering, or parsing occurs before the
  acknowledgment is returned.
- **SC-002**: A deck registered against a reachable, well-formed file reaches a searchable state
  with no manual intervention, and its status is observable at every step through the same status
  check used for videos and papers.
- **SC-003**: For a deck of at least 30 slides, a question whose supporting material appears on at
  least 3 well-separated slides returns **at least 3 distinct citations from that deck, each naming
  a different slide** (up to the cap in SC-006). Two hits landing on the same slide return exactly
  one citation for that slide.
- **SC-004**: 100% of returned deck citations name a slide that matches the slide of the point that
  was actually retrieved; 0% of slide numbers shown to the user originate from the answering model,
  and 0% of invented citation references survive to the user.
- **SC-005**: 0% of deck citations display a playback timestamp, `00:00`, or a media playback URL,
  and 0% of deck evidence handed to the answering model is labelled by a time.
- **SC-006**: With one video, one paper, and one deck indexed and one question all three cover, a
  single answer returns citations from all three, each with the locator its kind demands. This holds
  when the deck matches strongly on more than 3 slides: no more than 3 citations come from that one
  deck, and neither the video nor the paper is crowded out.
- **SC-007**: With no LLM or embeddings API key configured anywhere, a deck indexes (with zero
  captioned slides), retrieves, and produces citations in 100% of trials.
- **SC-008**: 0% of caption-derived passages are displayed or handed to the answering model as text
  printed on the slide; every one is marked as a machine description.
- **SC-009**: For a library with no decks, a set of questions asked before and after this change
  returns identical citations in identical order, and video moments' time-window grouping is
  unchanged.
- **SC-010**: A deck citation shows the correct slide's thumbnail in 100% of cases, including when
  only the text branch retrieved the slide; 0% of citations render an empty preview, a placeholder
  for a slide that exists, or another slide's image. A citation from an image-only retrieval reads
  correctly with no excerpt.
- **SC-011**: A PDF deck and a PPTX deck of the same content produce the same citation shape and
  equivalent retrieval behaviour for the same question.
- **SC-012**: An image-only deck (zero extractable text) reaches `indexed` and returns at least one
  citation for a question about its visual content.
- **SC-013**: With one tenant holding 20 pending decks and a second tenant registering 1 video
  immediately afterwards, the second tenant's video begins processing within the first 2 scheduling
  rounds. Across a mixed backlog run, simultaneously in-progress items never exceed the configured
  ceiling in any observation.
- **SC-014**: Re-running ingest for the same deck leaves the same number of points in both
  collections and the same number of slide images as the first run — zero duplicates.
- **SC-015**: Deleting a deck removes it from results immediately: the same question asked after
  deletion returns zero citations from that deck, and its slide images are no longer served.
- **SC-016**: Every failure mode listed in the Edge Cases reports a distinguishable, human-readable
  reason; no failure leaves an item stuck in a non-terminal state or marked searchable with zero
  indexed points.
- **SC-017**: A deck of more than 500 slides is rejected with a limit-exceeded reason and leaves
  zero indexed points and zero stored slide images.

## Assumptions

- **Slide numbering** refers to physical slide position counting from 1, not any number printed on
  the slide. This is stated consistently wherever slides are shown.
- **Slide grouping proximity** for fusion is *the same slide* — one citation per slide per deck.
  This is the simplest rule satisfying slide-distinct citations with no duplicate slide citations;
  no configurable slide-window knob is introduced.
- **"Sparse text"** — the condition that makes a slide eligible for captioning — is a judgment the
  implementation defines; the spec requires only that text-rich slides are not captioned and that
  the per-deck captioned count is bounded by a fixed constant.
- **Accepted input formats** are PDF and PPTX. Legacy PPT, ODP, Keynote, and Google Slides export
  links are not accepted and fall under the unsupported-file-type failure reason.
- **Deck vs. paper is declared by the operator at registration**, not inferred from the file: a PDF
  registered as a deck is treated as a deck, and a PDF registered as a paper as a paper. No
  auto-classification is attempted.
- **Duplicate detection** for decks reuses the existing content-identity mechanism (same tenant +
  same content identity ⇒ recognized rather than re-indexed).
- **The existing branch confidence thresholds apply unchanged** to deck points in both collections;
  no deck-specific threshold is introduced (D-003).
- **Citation link durability**: a URL-registered deck's link is only as durable as its origin URL,
  and opening at a specific slide depends on what the origin and the viewer support — where a
  deep-link to a slide is not supported, the link opens the deck and the slide number remains
  correct in the citation text. An uploaded deck links to the stored object. Accepted for v1.
- **Slide images are durable and served through the existing per-item image path**, so no new
  serving route, signing scheme, or CDN behaviour is introduced.
- **Verification bar**: this project has no test suite. Acceptance is demonstrated by an actual run —
  register a deck of each format, poll to `indexed`, ask a question, inspect the returned citations —
  with the observed output recorded.
- **Registration surface** continues to deviate from ASSIGNMENT.md's `POST /admin/documents` exactly
  as feature 001 recorded and justified. That decision is not reopened here.

## Out of Scope

- OCR of raster-only slides beyond the vision-model caption path.
- PPTX speaker notes (D-004) — they are not part of the slide a viewer sees.
- Figure, table, and chart data extraction; formula parsing.
- Animation and build-step awareness; slide-to-slide narrative structure or outline modelling.
- Renaming the `ms_videos` manifest table or its video-shaped column names (D-001).
- Any new admin route family, admin module, or streaming/subscription status endpoint. The
  `POST /admin/documents` deviation recorded in feature 001 is not reopened.
- A third vector collection, a third retrieval branch, or a deck-specific search call (D-003).
- Re-tuning branch confidence thresholds or the cross-modal boost (settled by D-009/FR-032).
- Auto-detecting whether an uploaded PDF is a paper or a deck.
- Exposing decks in the browser UI beyond what the existing shared item list and citation rendering
  give for free.
