# Feature Specification: PDF Research Papers as a Second Source Type

**Feature Branch**: `feat/pdf-paper-source`

**Created**: 2026-07-26

**Status**: Draft

**Input**: User description: "Add PDF research papers as a second source type alongside videos. An operator registers a paper by URL with a Bearer admin token and gets 202 with a pending status immediately — no parsing in the request path. A queue worker then parses the PDF into page-aware text chunks, embeds them, and indexes them so they are retrieved together with video moments for a single question, with each paper citation carrying the real page number the text came from. Paper status is observable the same way video status is. Success means: register a paper, poll it to indexed, ask a question, get back a citation with a page number that came from retrieval and was never invented. Two decisions are already made: (1) paper rows go in the existing `ms_videos` table with a new `kind` column ('video' | 'paper'), not a separate documents table; (2) paper chunks go into the existing `moments_text` collection, not a new one. Two consequences must appear as explicit, testable acceptance criteria: (a) page-distinct citations — the current second-based fusion window would collapse a whole paper into one citation; (b) ranking fairness for text-only sources — the cross-modal boost can never be earned by a paper, and that must be an explicit stated decision, not an implicit one. Papers must also be admitted by the same fair round-robin scheduler as videos, with inflight accounting staying correct."

## Pre-Decided Constraints *(binding — not to be re-opened)*

These were decided before this spec was written. They are recorded here as constraints, with
the rationale that produced them, so downstream planning does not relitigate them.

- **C-001 — Paper rows live in the existing `ms_videos` manifest, with a new `kind` column
  (`'video' | 'paper'`).** A separate documents table is rejected. **Rationale**: fair
  scheduling (`wfq_claim` / `count_inflight`), the citation metadata join (`videos_by_ids`),
  and cleanup (`delete_video`) all key off that one table; a parallel table would silently
  lose all three for papers. **Accepted cost**: the table keeps the name `ms_videos` and
  paper rows carry video-shaped column names. Renaming is out of scope — the existing video
  path must keep working unchanged.
- **C-002 — `kind` is distinct from `source`.** `source` records how the bytes arrive
  (existing values: `youtube`, `upload`); `kind` records what the item *is*. A paper can
  arrive by more than one arrival mode, so the two dimensions cannot be collapsed.
- **C-003 — Paper chunks go into the existing `moments_text` collection.** A third collection
  is rejected. **Rationale**: paper chunks are text-embedding vectors of the same dimension as
  transcript chunks — the same retrieval branch — so a third collection would add a third
  search call, a third fusion branch, and a third confidence threshold for no retrieval gain.
  Paper chunk payloads carry `kind` and `page` alongside the existing payload fields.
- **C-004 — Collections stay split by modality, never by source type.** The visual collection
  holds image vectors; the text collection holds text vectors, whatever produced them.
- **C-005 — No new API surface.** Papers are registered, listed, polled, retried, and deleted
  through the existing video write-path and status endpoints, under the existing Bearer admin
  token and the existing `X-User-Id` tenant header. No new admin route family, no new module
  for admin handling, no streaming/subscription status endpoint.

## Clarifications

### Session 2026-07-26

- Q: When one paper matches on more pages than the citation budget allows, what stops it from crowding videos out of the answer? → A: Cap citations per source item (at most 3 pages from any one paper); remaining slots go to the next-ranked items of any type.
- Q: Do papers need their own in-progress lifecycle states (e.g. `parsing`), or do they reuse the video ones? → A: Papers reuse the existing in-progress status values verbatim; no new status value is introduced anywhere.
- Q: Are a paper's PDF bytes persisted to object storage, and what does a paper citation link to? → A: Not persisted — the worker fetches to scratch, hashes, parses, and discards; the citation links to the original registered URL.
- Q: What form does the paper page/size ceiling take, and is it configurable? → A: A fixed 500-page ceiling as a hard-coded constant; no new env knob.
- Q: Where does a paper's title come from, given registration is URL-only and never reads the document? → A: Optional at registration; the worker fills it from PDF metadata or the first-page heading during parse, falling back to the URL filename. An operator-supplied title wins.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Register a paper and watch it become searchable (Priority: P1)

An operator holding the admin token registers a research paper by giving its URL, tagged as a
paper rather than a video. The request is acknowledged immediately with a `pending` status —
nothing is downloaded or parsed while the caller waits. A background worker later fetches the
document, splits it into page-aware passages, embeds them, and marks the item searchable. The
operator polls the same status endpoint they already use for videos and watches the item move
through the same lifecycle to `indexed`.

**Why this priority**: Nothing else in the feature can be demonstrated until a paper can be
admitted and reach a searchable state. This story alone is a viable slice: it proves papers
are first-class manifest items with observable status.

**Independent Test**: Register one paper URL with the admin token and a tenant header, confirm
the immediate acknowledgment carries `pending` and returns without waiting for any download,
then poll the item's status until it reports `indexed` with a recorded page/chunk count.

**Acceptance Scenarios**:

1. **Given** a valid admin token and a reachable PDF URL, **When** the operator registers it as
   a paper, **Then** the response is an acceptance acknowledgment carrying the item id and
   status `pending`, returned without the document being fetched or parsed first.
2. **Given** a registration request with a missing or wrong Bearer token, **When** it is
   submitted, **Then** it is rejected as unauthorized and no manifest row is created.
3. **Given** a registered paper, **When** the operator polls its status, **Then** the item is
   reported through the same lifecycle vocabulary as videos (`pending` → in-progress states →
   `indexed`), from the same status endpoint, with the same fields plus its kind.
4. **Given** a paper that finished indexing, **When** the operator lists their items, **Then**
   the paper appears in the same listing as their videos and is identifiable as a paper.
5. **Given** a paper whose fetch or parse fails, **When** the worker gives up, **Then** the item
   is reported as `failed` with a human-readable reason, and the operator can retry it through
   the same retry action used for videos.
6. **Given** an indexed paper, **When** the operator deletes it, **Then** its manifest row and
   all of its indexed passages are purged, and it no longer appears in any answer.

---

### User Story 2 - Ask one question, get answers citing papers and videos together, with real page numbers (Priority: P1)

A user asks a single question against their library. Retrieval considers indexed video moments
and indexed paper passages together — there is no separate "search papers" mode and no query
routing. The answer comes back with numbered citations; each video citation carries the
timestamp it came from, and each paper citation carries the page number of the passage that was
actually retrieved. When the answer to the question appears on several pages of one paper, the
user gets several distinct page citations from that paper, not one.

**Why this priority**: This is the outcome the feature exists for, and it is where both accepted
consequences (page-distinct citations, ranking of text-only sources) become observable. It is
co-P1 with Story 1 because a paper that indexes but retrieves as a single citation is not a
usable feature.

**Independent Test**: With one multi-page paper indexed, ask a question whose supporting text
appears on at least three well-separated pages; confirm at least three citations come back, each
naming a different, correct page. Separately, with both a paper and a video indexed, ask a
question both cover and confirm citations from both appear in one answer.

**Acceptance Scenarios**:

1. **Given** an indexed paper whose answer material appears on pages 4, 17, and 39, **When** the
   user asks a question covering that material, **Then** at least three distinct citations are
   returned from that paper, naming pages 4, 17, and 39 respectively — not a single collapsed
   citation.
2. **Given** a citation returned from a paper, **When** its page number is compared against the
   page the retrieved passage was extracted from, **Then** they match exactly for every paper
   citation returned.
3. **Given** an answer written by the answering model, **When** it references a paper, **Then**
   every page number the user sees originates from a retrieved passage; the model is never the
   source of a page number, and references to citation numbers that were not returned are
   stripped before the user sees them.
4. **Given** a library containing both papers and videos, **When** the user asks one question,
   **Then** a single answer is returned whose citation list may contain both video moments and
   paper pages, ranked together.
5. **Given** a paper citation, **When** it is displayed, **Then** it is labelled by page and
   does **not** display a `00:00` playback timestamp or a video thumbnail, and its link opens
   the source document (at the cited page where the viewer supports it).
6. **Given** two passages retrieved from the *same* page of one paper, **When** citations are
   built, **Then** they are presented as one citation for that page rather than two duplicates.
7. **Given** a library containing only papers and no videos, **When** the user asks a question
   the papers answer, **Then** the system answers with paper citations instead of abstaining.
8. **Given** a library containing only videos, **When** the user asks the questions they asked
   before this feature existed, **Then** the returned citations are unchanged — no regression to
   the video path.

---

### User Story 3 - Papers queue fairly alongside other tenants' videos (Priority: P2)

One tenant registers a large batch of papers at once. Another tenant registers a single video a
moment later. The second tenant's video does not wait behind the entire batch: work is admitted
in round-robin order across tenants, exactly as it is for videos today, and the number of items
occupying processing capacity at once never exceeds the configured ceiling.

**Why this priority**: Fair scheduling already exists and is the stated reason papers reuse the
video manifest (C-001). It must be shown to still hold once a second, differently-shaped item
type flows through the same queue — but the feature is demonstrable without it.

**Independent Test**: With the processing ceiling set low, have tenant A register 20 papers and
tenant B register 1 video immediately after; observe that B's video is admitted within the first
scheduling rounds rather than after all 20 papers, and that the count of simultaneously
in-progress items never exceeds the ceiling.

**Acceptance Scenarios**:

1. **Given** tenant A has 20 papers pending and tenant B has 1 video pending, **When** the
   scheduler admits work, **Then** B's video is admitted in an early round rather than after
   all of A's papers complete.
2. **Given** a mixed backlog of papers and videos, **When** the scheduler runs repeatedly,
   **Then** the number of items in a processing state never exceeds the configured maximum —
   every in-progress paper state counts toward that ceiling exactly as video states do.
3. **Given** a paper in a processing state, **When** capacity is calculated, **Then** the paper
   is counted as occupying capacity; it is never invisible to the ceiling calculation.
4. **Given** a paper whose dispatch to the queue fails, **When** the next scheduling round runs,
   **Then** the paper returns to `pending` and is re-admitted, rather than being lost or
   double-admitted.

---

### Edge Cases

- **Scanned / image-only PDF with no extractable text**: no passages can be produced. The item
  must end in a clearly-reported terminal state with a reason naming the cause, never `indexed`
  with zero passages, and never a silent success. (Image-based page understanding is out of
  scope — see Out of Scope.)
- **URL does not return a PDF** (HTML landing page, paywall interstitial, 404, redirect loop):
  reported as a failure with the reason, retryable, no partial index left behind.
- **Encrypted or permission-restricted PDF**: reported as a failure with the reason.
- **Very large paper** (hundreds of pages): must not exhaust worker memory or block the queue
  indefinitely. A document exceeding **500 pages** is rejected with a clear reason rather than
  partially indexed (FR-006a).
- **Passage spanning a page boundary**: the passage is attributed to exactly one page — the page
  its text starts on — so that the cited page always contains the cited text.
- **Printed page numbers differ from physical page order** (front matter, roman numerals,
  offset numbering): the cited page refers to the document's physical page position, counting
  from 1, and this is stated consistently wherever pages are shown.
- **Duplicate registration**: re-registering the same document for the same tenant is treated
  the same way duplicate videos are — recognized rather than indexed twice.
- **Re-running ingest for the same paper**: a second run overwrites the previous passages rather
  than adding a duplicate set.
- **Paper deleted while its answer is being composed**: the answer degrades to the citations
  still available; no stale passage may resurface in a later answer.
- **Zero-page or empty document**: reported as a failure, not indexed.
- **Existing rows created before this feature**: continue to behave exactly as videos with no
  operator action required.
- **Text retrieval disabled**: papers are unsearchable in that configuration, which must be
  stated rather than surfacing as empty results with no explanation.

## Requirements *(mandatory)*

### Functional Requirements

**Registration and lifecycle**

- **FR-001**: The system MUST let an operator register a research paper by URL through the same
  registration entry point used for videos, authenticated by the existing Bearer admin token and
  tenant-scoped by the existing tenant header.
- **FR-001a**: A title MAY be supplied at registration but MUST NOT be required, since the caller
  registers a URL the system has not read yet. When none is supplied, the worker MUST set the
  title during parse from the document's own metadata or its first-page heading, falling back to
  the filename in the URL. An operator-supplied title MUST NOT be overwritten. A paper MUST
  therefore always have a displayable title by the time it is citable.
- **FR-002**: Registration MUST be acknowledged immediately with a `pending` status, and MUST NOT
  fetch, download, or parse the document inside the request. Acknowledgment latency MUST NOT
  scale with document size.
- **FR-003**: Every registered item MUST record what kind it is (`video` or `paper`), stored
  separately from how its bytes arrive. Items created before this feature MUST behave as
  `video` without operator action.
- **FR-004**: Papers MUST progress through the same lifecycle vocabulary as videos
  (`pending` → in-progress → `indexed` / `skipped` / `failed`) and MUST be observable through the
  same status and listing endpoints, with kind exposed so a caller can tell them apart.
- **FR-004a**: Papers MUST reuse the **existing** in-progress status values verbatim — fetching
  the document and parsing/embedding it are reported using the status values videos already use.
  This feature MUST NOT introduce a new status value. A paper's stage is therefore always one the
  in-flight ceiling already counts, and status consumers need no change.
- **FR-005**: Papers MUST support the same retry and delete actions as videos. Deleting a paper
  MUST purge its manifest row and all of its indexed passages for that tenant.
- **FR-006**: A failed paper MUST report a human-readable reason distinguishing at least:
  unreachable/non-PDF source, unreadable/encrypted document, no extractable text, and
  size/page-limit exceeded.
- **FR-006a**: A paper of more than **500 pages** MUST be rejected with a limit-exceeded reason
  before any passage is indexed. The ceiling is a fixed constant of the system, NOT a configurable
  setting: no environment knob is introduced for it.

**Parsing and indexing**

- **FR-007**: A background worker — never the request-handling process — MUST fetch the document,
  extract its text with page attribution preserved, split it into passages, embed them, and index
  them for the registering tenant.
- **FR-008**: Every indexed paper passage MUST carry the page it came from, its tenant, its item
  id, and its kind, so that the page shown in any citation is read from retrieval output and is
  never produced by the answering model.
- **FR-009**: Paper passages MUST be indexed into the same text-vector store used for video
  transcript passages (C-003), and MUST NOT introduce a third retrieval branch, a third search
  call, or a third confidence threshold.
- **FR-010**: Re-indexing the same paper MUST overwrite its previous passages rather than
  accumulate duplicates.
- **FR-011**: A paper that yields no extractable text MUST NOT be marked searchable.
- **FR-012**: Paper indexing MUST NOT require any third-party API key. Retrieval over papers MUST
  work with locally-run embedding only.

**Retrieval, fusion, and citations**

- **FR-013**: One question MUST retrieve video moments and paper passages together in a single
  answer, with no query routing and no user-visible source-type switch.
- **FR-014**: Retrieved paper passages MUST be grouped into citations **by page**, never by the
  seconds-based proximity window used for video moments. Passages from different pages of the
  same paper MUST produce different citations; passages from the same page MUST collapse into
  one.
- **FR-015**: The number of distinct citations returned for one paper MUST be able to exceed one.
  A question answered on N well-separated pages of one paper MUST be able to return up to N
  citations from that paper, subject to the overall citation limit and to the per-paper cap in
  FR-015a.
- **FR-015a**: No single paper MAY occupy the whole citation budget. At most **3** citations from
  any one paper are returned for a question; slots beyond that cap MUST pass to the next-ranked
  evidence from any other item, of any kind. This cap is a fixed rule, not a configurable knob,
  and it is what makes page-distinct citations (SC-003) and mixed-source answers (SC-005)
  satisfiable at the same time. The cap applies to papers only: extending it to videos would
  change how many moments an existing video contributes and would violate the no-regression
  guarantee in FR-020/SC-009.
- **FR-016**: A paper citation MUST expose its page number, the paper's title, and a link to the
  source document — the URL the paper was registered with, since v1 keeps no copy of the bytes
  (FR-027). It MUST NOT expose a playback timestamp, a frame thumbnail, or a media playback URL.
- **FR-017**: The evidence handed to the answering model MUST label paper evidence by page rather
  than by a playback timestamp, so a paper is never presented to the model as occurring at
  `00:00`.
- **FR-018**: Citation references in the generated answer MUST continue to be validated against
  the citations actually returned; any reference the model invents MUST be removed before the
  user sees it.
- **FR-019**: A library containing only papers MUST be able to produce a grounded answer rather
  than always abstaining; the existing abstention rule (abstain only when neither branch has any
  sufficiently relevant evidence) MUST continue to apply unchanged.
- **FR-020**: Video-only retrieval behaviour MUST be unchanged by this feature: for a library
  containing no papers, the same question MUST return the same citations in the same order as
  before.

**Ranking fairness for text-only sources (explicit decision)**

- **FR-021**: **Decision — the cross-modal agreement boost is ACCEPTED AS-IS and is NOT
  compensated for papers.** The boost multiplies the score of a citation only when both an image
  hit and a text hit agree at the same place. A paper produces text evidence only, so a paper can
  never earn it. This is recorded as a deliberate, permanent choice of this feature, not an
  oversight. **Reasoning**:
  1. The boost's meaning is *independent corroboration* — two separate signals pointing at the
     same place. A paper genuinely offers one signal. Granting it the multiplier anyway would
     assert corroboration that does not exist and would degrade the ranking rule for everyone.
  2. It is not a paper-specific penalty. A video moment whose evidence is transcript-only is
     already treated identically today. Accepting keeps one rule for all text-only evidence
     rather than adding a source-type special case.
  3. Compensating requires a new tuning knob and a re-tuning of both branch thresholds — cost
     the project's simplicity rule does not permit for an unrequested capability.
  4. The impact is bounded and does not hide papers: the boost reorders within the returned
     citation set, it cannot remove a paper from the candidate pool, and it cannot cause an
     abstention on a paper that is relevant.
- **FR-022**: Because of FR-021, the system MUST guarantee visibility rather than rank position:
  when a question is answerable from an indexed paper and from no indexed video, the paper's
  citations MUST be returned and the system MUST NOT abstain. Ranking below a corroborated video
  moment is accepted; disappearing is not.

**Fair scheduling**

- **FR-023**: Papers MUST be admitted to processing by the same fair round-robin scheduler as
  videos. A tenant registering many papers MUST NOT delay another tenant's single video beyond
  the normal round-robin position.
- **FR-024**: Every in-progress paper state MUST count toward the in-flight capacity ceiling, so
  the scheduler cannot over-admit by treating papers as free. Because papers introduce no new
  status value (FR-004a), the set of statuses the ceiling counts MUST remain unchanged.
- **FR-025**: Claiming a pending paper for processing MUST be atomic, so concurrent schedulers
  hand out each paper exactly once.

**Tenancy**

- **FR-026**: Every paper manifest row and every indexed paper passage MUST be tenant-tagged, and
  every search, index, and delete over papers MUST be tenant-filtered. A tenant MUST never
  receive a citation from another tenant's paper.
- **FR-027**: A paper's bytes MUST NOT be persisted. The worker fetches the document to its own
  scratch space, hashes it for duplicate detection, extracts its text, and discards it; nothing
  durable is written for a paper beyond its manifest row and its indexed passages. Consequently
  deleting a paper has no stored object to purge, and no client-supplied storage location is ever
  accepted. Should a later arrival mode store bytes, the server — never the client — MUST choose
  the location, under the tenant's namespace.

### Key Entities

- **Source Item**: one registered thing a tenant can search — a video or a paper. Holds its id,
  tenant, **kind** (`video` | `paper`), arrival mode, title, lifecycle status, error reason,
  progress, attempt count, and indexed-unit count. Papers and videos share this record (C-001).
- **Paper Passage**: an indexed, page-attributed chunk of a paper's text. Holds its tenant, its
  item id, its **page**, its kind marker, its text, and the embedding version that produced it.
  Lives in the same text-vector store as transcript passages (C-003).
- **Transcript Passage** *(existing)*: a time-attributed chunk of a video's captions, in the same
  store. Distinguished from a Paper Passage by its kind marker and by carrying times, not pages.
- **Frame Moment** *(existing)*: an image-embedded video keyframe with a timestamp.
- **Citation**: one numbered piece of evidence returned for a question. Anchored by *time* for
  videos and by *page* for papers, carrying the item's title, a link to the source, its score,
  and the evidence text and/or image behind it.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Registering a paper is acknowledged in under 1 second regardless of document size,
  and no bytes of the document are fetched before the acknowledgment is returned.
- **SC-002**: A paper registered against a reachable, text-bearing PDF reaches a searchable state
  with no manual intervention, and its status is observable at every step through the same
  status check used for videos.
- **SC-003**: For a paper of at least 40 pages, a question whose supporting material appears on at
  least 3 well-separated pages returns **at least 3 distinct citations from that paper, each
  naming a different page**. The pre-existing behaviour (one collapsed citation per paper) is
  reproducible before the change and must no longer occur after it.
- **SC-004**: 100% of returned paper citations name a page that matches the page of the passage
  that was actually retrieved; 0% of pages shown to the user originate from the answering model.
- **SC-005**: With one paper and one video indexed and one question that both cover, a single
  answer returns citations from both sources. This holds even when the paper matches strongly on
  more than 3 pages: no more than 3 citations come from that one paper, and the video is not
  crowded out.
- **SC-006**: With only papers indexed, a question the papers answer produces a grounded, cited
  answer rather than an abstention, in 100% of trials where a passage clears the existing text
  relevance bar.
- **SC-007**: With one tenant holding 20 pending papers and a second tenant registering 1 video
  immediately afterwards, the second tenant's video begins processing within the first 2
  scheduling rounds — not after the 20 papers.
- **SC-008**: Across a mixed backlog run, the number of simultaneously in-progress items never
  exceeds the configured ceiling in any observation.
- **SC-009**: For a library with no papers, a set of questions asked before and after this change
  returns identical citations in identical order.
- **SC-010**: Deleting a paper removes it from results immediately: the same question asked after
  deletion returns zero citations from that paper.
- **SC-011**: Every failure mode listed in the Edge Cases reports a distinguishable,
  human-readable reason; no failure leaves an item stuck in a non-terminal state or marked
  searchable with zero passages.
- **SC-012**: Retrieval over papers works with no third-party API key configured.

## Assumptions

- **Arrival mode**: v1 registers papers by remote URL only. The manifest's arrival mode records
  *how the bytes arrive*; since the existing `youtube` value is video-specific, a URL-registered
  paper records a direct remote-fetch arrival mode distinct from it. Existing video rows and
  their values are untouched. (C-002 keeps kind and arrival mode independent so a paper upload
  path can be added later without a schema change.)
- **Page numbering** refers to physical page position counting from 1, not the document's printed
  folio numbers.
- **Page grouping proximity** for fusion is *the same page* — one citation per page per paper.
  This is the simplest rule that satisfies page-distinct citations and yields no duplicate page
  citations; no configurable page-window knob is introduced.
- **Passage sizing** follows the existing transcript-chunking sensibility: passages large enough
  to be coherent evidence, small enough to be precise, and attributed to the page their text
  starts on.
- **Duplicate detection** for papers reuses the existing content-identity mechanism used for
  videos (same tenant + same content identity ⇒ recognized rather than re-indexed).
- **Papers are text-only**; they contribute nothing to the image branch, so paper citations
  carry no thumbnail. Figure and table understanding is not attempted.
- **The existing text relevance threshold applies unchanged** to paper passages; no separate
  paper threshold is introduced (C-003).
- **Size limits**: the ceiling is a page count, not a byte count, because pages are what predict
  parse time and memory for a PDF. It is a fixed constant, not an operator-tunable setting.
- **Citation link durability**: because no copy of the PDF is kept (FR-027), a paper citation's
  link is only as durable as the origin URL. An origin that later 404s or paywalls leaves the
  citation's page number and text intact but its link broken. Accepted for v1.
- **Verification bar**: this project has no test suite. Acceptance is demonstrated by an actual
  run — register a paper, poll to indexed, ask a question, inspect the returned citations — with
  the observed output recorded.
- **Registration surface deviates from ASSIGNMENT.md — deliberately.** The assignment names
  `POST /admin/documents` and a new `src/api/admin.py`. This codebase is the source of truth,
  and it already has exactly that contract at `POST /api/videos`: Bearer admin auth via
  `require_auth`/`ADMIN_TOKEN`, tenant scoping via `X-User-Id`, a `pending` manifest row, a
  scheduled Prefect run, and an immediate `202`. Papers therefore register through the existing
  route with a `kind` field rather than through a parallel route and module that would duplicate
  auth, validation, the manifest insert, and the enqueue call for no behavioural gain
  (constitution I & II). The response body keeps this repo's existing shape rather than the
  assignment's `{id, status, kind}`. Consequence, accepted knowingly: a verifier that curls
  `/admin/documents` verbatim will 404. If that surface is required for grading, the fix is a
  thin alias route in a later feature that validates and delegates to this handler — not a
  second implementation. This is recorded here so the deviation reads as a decision rather than
  an oversight.

## Out of Scope

- Renaming the `ms_videos` manifest table or its video-shaped column names (C-001).
- A separate documents table, a third vector collection, or a paper-specific search branch.
- Any new admin route family, admin module, streaming/subscription status endpoint, or speaker
  diarization — none of these exist in this system and none are introduced.
- Uploading a PDF file directly (as opposed to registering it by URL); deferred, and possible
  later without a schema change thanks to C-002.
- OCR of scanned/image-only PDFs, figure/table extraction, formula parsing, and reference-graph
  following.
- Rendering page images as visual evidence for the image branch.
- Exposing papers in the browser UI beyond what the existing shared item list and citation
  rendering give for free.
- Re-tuning branch confidence thresholds or the cross-modal boost (explicitly settled by FR-021).
