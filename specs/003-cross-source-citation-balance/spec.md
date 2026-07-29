# Feature Specification: Cross-Source Citation Balance

**Feature Branch**: `feat/cross-source-citation-balance`

**Created**: 2026-07-29

**Status**: Draft

**Input**: User description: "Cross-source citation balance: make one question return evidence from every kind of source that actually has it. Papers and decks already ingest, index, and render their own citations (page and slide locators, deeplinks, thumbnails, per-kind LLM anchors). What does NOT work is the mix: on a corpus holding videos, papers, and decks, a single question overwhelmingly returns citations from one kind, usually video, even when a paper page or a deck slide answers it just as directly. The cause is structural, not a bug in any one kind. A paper is only ever indexed as text, so it can score on one retrieval branch. Videos and decks are indexed as both images and text, so they can score on two. On top of that, the agreement boost that rewards a window matched by both branches is applied only to videos. The result is that at equal true relevance a video's fused score is several times a paper's, and papers and decks get pushed out of the top-K before the LLM ever sees them. There is today no mechanism that reserves any share of the answer for other kinds — only a per-document cap that limits how much ONE paper or deck can dominate. Done means: a question genuinely answered by a talk, a paper and a deck draws on more than one of them with correct locators; scores are comparable across kinds; a single-kind corpus behaves exactly as today with no forced diversity; and the synthesized answer treats mixed evidence as complementary, speaking about 'sources' rather than 'videos'. Retrieval stays keyless, the confidence gate still abstains with no LLM call, every citation keeps a real locator, tenant filtering is unchanged, and no re-ingest or re-embed is required."

## Pre-Decided Constraints *(binding — not to be re-opened)*

These were decided before this spec was written. They are recorded here with the rationale that
produced them so downstream planning does not relitigate them. They extend, and never contradict,
features 001 and 002.

- **D-001 — This is a read-path change only.** The fix lives entirely in how already-indexed
  evidence is fused, ranked, selected, and described to the answering model. No ingest stage, no
  embedding model, no vector payload, no collection, and no stored point may change.
  **Rationale**: an existing tenant must get the benefit on their existing index the moment the
  change ships. **Accepted cost**: nothing can be fixed by indexing papers on a second branch, even
  though that would also close the gap — that is a different, re-ingest-shaped feature.
- **D-002 — The citation payload keeps its current shape.** No field is renamed, removed, or
  repurposed; no consumer of a citation has to change to read it. New *internal* ranking state may
  exist, but it MUST NOT alter the citation contract the UI and the no-LLM fallback already read.
- **D-003 — Balance never lowers the relevance bar.** No mechanism introduced here may surface
  evidence that the current system would consider irrelevant. A padded citation is strictly worse
  than a missing one, and "the citation list looks varied" is not a goal in itself. Diversity is
  only ever a tie-break or a handicap removal among evidence that already qualifies.
- **D-004 — The abstain gate is untouched in its trigger condition.** It still runs on the raw
  per-branch bests, still fires before any LLM call, and still abstains when neither branch clears
  its threshold. Only the *wording* of the abstain message changes (from "videos" to "sources").
- **D-005 — Tuning constants are fixed constants of the system, not new environment knobs.** Any
  balance parameter follows the `MAX_CITATIONS_PER_DOCUMENT` precedent: a named constant in the
  read path, not a new entry in configuration and `.env.example` (constitution I).
  **Rationale**: no knob was requested, and a knob is permanent surface area.
- **D-006 — One kind-neutral rule, not three parallel branches.** The fix MUST generalize the
  existing kind-aware fusion rules rather than add a per-kind special case for each of video,
  paper, and deck (constitution II). A fourth source kind added later must inherit the behavior
  without new balance code.
- **D-007 — The existing per-document cap survives.** The fixed cap that stops one paper or one
  deck from occupying the whole citation budget stays in force and stays document-only. Balance
  across *kinds* and the cap within *one document* are different concerns and both apply.

## Clarifications

### Session 2026-07-29

- Q: Should cross-kind balance be a guaranteed floor of positions per kind, or purely a scoring adjustment that removes the branch-coverage handicap and then ranks strictly by merit? → A: Pure score normalization — neutralize the branch-coverage advantage so scores are comparable across kinds, then rank strictly by merit, with no reserved or guaranteed positions for any kind.
- Q: How strict is the "single-kind corpus behaves exactly as today" guarantee? → A: Strict — within-kind ordering is preserved exactly for every kind. The fix is confined to rescaling under-covered kinds upward; the agreement adjustment may be restated in kind-neutral terms but MUST NOT change which windows earn it.
- Q: How is "the answer spans sources" measured objectively? → A: Compare the set of source kinds in the returned citation list against the per-question label of kinds that genuinely answer it — reporting recall (labelled kinds that appeared) and false-positive rate (unlabelled kinds that appeared). Measured on the citation list, not the answer prose, so verification needs no answering model and re-runs identically.
- Q: What breaks a tie between windows of different kinds after rebalancing? → A: A fixed identity key (item id, then locator/timestamp) applied only when the tied windows are of different kinds; same-kind ties preserve today's stable ordering exactly.
- Q: What form does the reproducible evaluation set take? → A: A labelled question file plus a thin runner committed under `examples/`, printing per question the citation-list kinds and the recall/false-positive tally. No test framework and no CI wiring.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - A mixed corpus answers from more than one kind (Priority: P1)

A user has indexed a conference talk, the paper that talk is based on, and the slide deck presented
alongside it. They ask one question whose answer is genuinely stated in all three. Today they get
back an answer cited almost entirely to the talk. They should instead get one answer that draws on
whichever of the three actually say it — the talk at a timestamp, the paper at a page, the deck at
a slide — each citation carrying its own correct locator, thumbnail where one exists, and working
deeplink.

**Why this priority**: This is the entire point of the feature. Every other story is either a
guardrail on this one or a presentation improvement over it. Papers and decks are already fully
ingestable and citable; if they never reach the answer, that work is invisible to users.

**Independent Test**: Seed a corpus with one video, one paper, and one deck that all cover the same
topic. Ask a question answerable from each. Verify the returned citation list contains at least two
distinct source kinds, and that each citation's locator points at content that really does address
the question.

**Acceptance Scenarios**:

1. **Given** a corpus containing a video, a paper, and a deck that each genuinely answer question Q,
   **When** the user asks Q, **Then** the citation list contains citations from at least two
   distinct source kinds, and each citation carries the locator appropriate to its kind (timestamp
   for the video, page for the paper, slide for the deck).
2. **Given** the same corpus and question, **When** the answer is inspected, **Then** every cited
   locator resolves to real indexed evidence — no page, slide, or timestamp appears that was not
   returned by retrieval.
3. **Given** the same corpus and question, **When** the citations are compared with the pre-change
   behavior, **Then** the non-video kinds that were previously ranked out of the top-K now appear
   in it, without any previously-relevant video evidence being dropped in favor of less relevant
   non-video evidence.

---

### User Story 2 - Ranking reflects relevance, not branch coverage (Priority: P1)

A user asks a question where a paper page is the single best answer and a video moment is only
loosely related. Today the video wins because it can score on two retrieval branches and receives
an agreement boost the paper can never earn. The user should see the paper page ranked first,
because it is the better answer.

**Why this priority**: Equal-priority with Story 1 because it is the mechanism that makes Story 1
honest. Without comparable scores, any cross-kind mixing is arbitrary rather than merit-based, and
the ranking within the citation list stays misleading.

**Independent Test**: Construct a question with a strong paper match and a weak video match, and a
mirror question with a strong video match and a weak paper match. Verify that in each case the
stronger evidence outranks the weaker one, independent of kind.

**Acceptance Scenarios**:

1. **Given** a paper page that is a strong match and a video moment that is a weak match for the
   same question, **When** the user asks it, **Then** the paper citation is ranked above the video
   citation.
2. **Given** the same content present as a video moment, a paper page, and a deck slide, all
   matching the question equally well, **When** the user asks it, **Then** the three appear at
   adjacent ranks rather than separated by several positions in kind order, and all three fall
   inside the returned citation list when the list is large enough to hold them.
3. **Given** a window matched by both the image branch and the text branch, **When** its score is
   compared with a window of the same true relevance whose kind is only indexed on one branch,
   **Then** the difference in score attributable purely to branch coverage is eliminated.

---

### User Story 3 - No forced diversity, no padding (Priority: P1)

A user whose corpus contains only videos, or who asks a question only one kind can answer, sees
exactly what they see today. Nothing irrelevant is promoted into the answer merely to make the
citation list span more source kinds.

**Why this priority**: Equal-priority with Stories 1 and 2 because it is the failure mode that
would make this feature a net regression. A balance mechanism that pads is worse than the current
imbalance, since it converts a missing citation into a wrong one and undermines trust in every
citation the system returns.

**Independent Test**: Run a fixed set of questions against a video-only corpus before and after the
change and diff the citation lists. Separately, ask a mixed corpus a question only the video
answers, and verify no paper or deck citation appears.

**Acceptance Scenarios**:

1. **Given** a corpus containing exactly one source kind, **When** any question is asked,
   **Then** the returned citations are identical in content and order to the pre-change behavior.
2. **Given** a mixed corpus and a question that only the video evidence answers, **When** the user
   asks it, **Then** no paper or deck citation is added to the list purely to represent its kind.
3. **Given** a mixed corpus where a kind has candidates that all fall below the relevance bar,
   **When** the user asks the question, **Then** that kind contributes no citations, and the freed
   positions go to the next-best evidence of any kind.
4. **Given** a question nothing in the corpus answers, **When** the user asks it, **Then** the
   system abstains with no model call, exactly as it does today.

---

### User Story 4 - Mixed evidence reads as one grounded argument (Priority: P2)

When an answer does draw on a talk, a paper, and a deck, the user reads one coherent explanation in
which the paper page and the deck slide are presented as corroborating the claim made in the talk —
not three disconnected snippets stapled together. The system's language refers to "sources"
throughout, so a user with no video indexed is never told the system searched their videos.

**Why this priority**: P2 because it improves how a correct result reads rather than whether the
result is correct. Stories 1–3 deliver the retrieval fix and are independently valuable even if the
prose still reads as separate snippets; this story is worthless without them.

**Independent Test**: Ask a mixed-corpus question answered by several kinds and inspect the prose:
corroborating evidence from different kinds should be cited together on one claim. Separately,
inspect the abstain message and the no-model fallback text for kind-neutral wording.

**Acceptance Scenarios**:

1. **Given** citations from several source kinds that support the same claim, **When** the answer
   is synthesized, **Then** they are presented together as one grounded claim with a combined
   citation, rather than split across separate paragraphs solely because they come from different
   kinds.
2. **Given** citations from several source kinds that support *different* claims, **When** the
   answer is synthesized, **Then** those remain separate paragraphs, each with its own citation.
3. **Given** a question nothing answers, **When** the system abstains, **Then** the message refers
   to the user's sources, not specifically to videos.
4. **Given** no answering model is configured at all, **When** a question is asked, **Then** the
   retrieval-only summary is still produced, still names each match's own locator, and uses
   kind-neutral wording.

---

### Edge Cases

- **The text branch is disabled.** Papers have no image representation at all, so with the text
  branch off they can contribute nothing. Balance MUST NOT attempt to reserve a position for a kind
  that produced zero candidates, and MUST NOT fail or return an empty answer because of it.
- **More kinds than citation positions.** The citation budget is small (single digits) and there
  are three kinds. When the budget cannot hold a share of every kind, the system MUST fall back to
  strict relevance order rather than shrinking every kind's representation to fit.
- **A kind is present in the corpus but returned no candidates.** No position is held open for it;
  the slate fills with the best available evidence.
- **Ties after rebalancing.** Two windows of different kinds with identical adjusted scores are
  ordered by a fixed identity key (item id, then locator or timestamp), so that repeating the same
  question against an unchanged index returns the same list. Two windows of the *same* kind keep
  the order they have today.
- **One document matches everywhere.** A single paper matching on many pages still cannot exceed
  the per-document cap, and the balance mechanism MUST NOT be a way around that cap.
- **A window whose only hit is on the branch that scores its kind weakly.** A deck slide found only
  by its rendered image, with no extractable text, must remain eligible and must still render its
  slide-number locator and thumbnail.
- **Scoped search.** When the user has restricted the question to selected items, balance operates
  only over the kinds present in that selection.
- **Pre-change indexes.** A tenant whose content was indexed before this change gets the benefit
  with no re-ingest, re-embed, or backfill of any kind.

## Requirements *(mandatory)*

### Functional Requirements

#### Score comparability

- **FR-001**: The system MUST NOT increase an evidence window's fused ranking score merely because
  its source kind happens to be indexed on more retrieval branches than another kind. At equal true
  relevance, evidence of different kinds MUST receive comparable fused scores.
- **FR-002**: Any agreement adjustment that rewards corroboration between the image branch and the
  text branch MUST be defined by a rule stated in kind-neutral terms and applied consistently to
  every kind that rule admits. A kind MUST NOT be excluded from — or granted — the adjustment by
  name. Restating the rule MUST NOT change which windows earn the adjustment: the set of windows
  receiving it after the change MUST be identical to the set receiving it today.
- **FR-003**: Within a single source kind, the relative ordering of evidence MUST be preserved
  exactly as it is today, so that no user sees their existing ranking of one kind's results shuffle
  as a side effect of cross-kind comparability. This guarantee is strict and applies to every kind:
  comparability MUST be obtained by rescaling an under-covered kind's scores upward relative to
  other kinds, never by altering how any kind's windows are scored relative to one another.
- **FR-004**: Ranking MUST be deterministic: the same question against an unchanged index MUST
  return the same citations in the same order, including when adjusted scores tie across kinds.
  When two tied windows are of different kinds, their order MUST be fixed by a stable identity key
  (item id, then locator or timestamp) rather than by the order the retrieval branches returned
  them in. When two tied windows are of the same kind, their existing relative order MUST be left
  untouched, per FR-003.

#### Cross-kind representation

- **FR-005**: When a question has qualifying evidence in more than one source kind, the citation
  list handed to the answering model MUST be able to contain more than one kind. No kind may be
  structurally incapable of reaching the list.
- **FR-006**: Cross-kind representation MUST be achieved solely by making scores comparable across
  kinds and then ranking strictly by adjusted relevance. The system MUST NOT reserve, guarantee, or
  hold open any citation position for a source kind, and MUST NOT include evidence that would not
  qualify as relevant on its own merits. Cross-kind representation MUST NEVER be achieved by
  lowering the relevance bar for a kind that is under-represented.
- **FR-007**: When only one source kind has qualifying evidence, the citation list MUST contain
  only that kind, and MUST be identical to what the pre-change system returns.
- **FR-008**: When the citation budget is too small to represent every kind that has qualifying
  evidence, the system MUST fill it in adjusted-relevance order rather than reducing every kind's
  share to force a token position for each.
- **FR-009**: The existing per-document citation cap MUST remain in force, MUST continue to apply
  to papers and decks and not to videos, and MUST NOT be bypassable by the cross-kind mechanism.

#### Answer synthesis and wording

- **FR-010**: The answering model's instructions MUST describe its evidence as numbered moments
  drawn from the user's *sources*, covering spoken content, printed pages, and slides, rather than
  describing the task as answering about a video.
- **FR-011**: The answering model's instructions MUST direct it to treat evidence from different
  source kinds that supports the same claim as complementary corroboration — cited together on one
  claim — while keeping evidence that makes genuinely different points in separate claims.
- **FR-012**: The abstain message MUST refer to the user's sources rather than specifically to
  videos, and MUST remain a single honest sentence that invents nothing.
- **FR-013**: Each moment presented to the answering model MUST continue to carry the anchor
  appropriate to its kind — a timestamp for a video moment, a page for a paper, a slide number for
  a deck — and the model MUST NOT be given, or be able to infer, an anchor of the wrong type for a
  kind.
- **FR-014**: The no-model fallback summary MUST continue to work with no answering model
  configured, MUST name each match by its own kind-appropriate locator, and MUST use kind-neutral
  wording.
- **FR-015**: Invented citation references MUST continue to be stripped from generated answers.

#### Preserved guarantees

- **FR-016**: Retrieval MUST remain keyless. No LLM or embeddings API key may become required for
  search, fusion, ranking, or the fallback answer.
- **FR-017**: The confidence gate MUST continue to abstain — with no model call — when neither
  retrieval branch's best raw score clears its threshold. Its trigger condition MUST be unchanged.
- **FR-018**: Every returned citation MUST continue to carry a real, clickable locator of the kind
  appropriate to its source, derived from retrieved evidence and never fabricated.
- **FR-019**: Per-tenant filtering MUST be unchanged: every search, every candidate, and every
  citation remains scoped to the requesting tenant.
- **FR-020**: The change MUST take effect over the existing index. No re-ingest, re-embed,
  backfill, migration, or payload rewrite may be required to obtain the benefit.
- **FR-021**: The citation payload contract MUST be unchanged — no field renamed, removed, or
  given new meaning.
- **FR-022**: Item-scoped search (restricting a question to selected items) MUST continue to work,
  with balance operating only across the kinds present in the selection.

#### Verification

- **FR-023**: The system MUST be verifiable against a fixed, reproducible evaluation set: a mixed
  corpus plus questions labelled with which source kinds genuinely answer them, so cross-kind
  representation can be measured rather than eyeballed. The metric MUST be computed from the
  returned citation list — not from the answer prose — by comparing the set of kinds it contains
  with the question's label, reporting recall (labelled kinds present in the list) and
  false-positive rate (unlabelled kinds present in the list). Because it reads only the citation
  list, the metric MUST be computable with no answering model configured.
- **FR-024**: The evaluation MUST cover the three regression cases as well as the target case: a
  single-kind corpus, a mixed corpus with a question only one kind answers, and a question no
  source answers.
- **FR-025**: The evaluation set MUST be committed to the repository as a labelled question file
  plus a thin runner that prints, per question, the source kinds in the citation list and the
  recall / false-positive tally. It MUST NOT introduce a test framework, a CI job, or any new
  configuration.

### Key Entities

- **Source kind**: The category of an indexed item — a talk, a paper, or a deck. Determines which
  locator a citation carries and, today, how many retrieval branches its evidence can score on.
- **Branch coverage**: How many retrieval branches a given kind's evidence is capable of appearing
  on. Papers cover one; videos and decks cover two. This is the structural asymmetry the feature
  neutralizes, and it is a property of the kind, not of any individual item.
- **Evidence window**: One retrievable unit of evidence — a moment in a talk, a page of a paper, a
  slide of a deck — carrying its best hit from each branch that found it, its kind, and its
  locator. This is what gets scored and ranked.
- **Adjusted score**: The window's ranking score after cross-kind comparability is applied. Used
  only for ordering and selection; it is not a similarity value, and the confidence gate continues
  to ignore it.
- **Citation slate**: The ordered, budget-limited set of windows handed to the answering model and
  returned to the user. Its composition follows adjusted-score order, constrained only by the
  per-document cap — no position is reserved for a kind.
- **Relevance bar**: The threshold a window must clear on its own merits to be eligible for the
  slate. Balance may reorder or reserve within the eligible set; it may never move this bar.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: On a labelled evaluation set of questions whose answers are genuinely present in more
  than one source kind, at least 80% of citation lists contain more than one kind, and recall of
  labelled kinds is at least 80%. Today this is near zero.
- **SC-002**: When identical content is indexed as a talk, a paper, and a deck, a question about it
  returns all three within the citation list, at ranks no more than two positions apart.
- **SC-003**: For a fixed regression question set against a single-kind corpus, 100% of answers
  return citations identical in content and order to the pre-change system.
- **SC-004**: For questions labelled as answerable by exactly one kind, the false-positive rate —
  the proportion of citation lists containing an unlabelled kind — does not increase relative to
  the pre-change system. No padding.
- **SC-005**: For questions no indexed source answers, the system abstains 100% of the time with
  zero answering-model calls, exactly as today.
- **SC-006**: The improvement is observable on an index built before the change, with zero items
  re-ingested and zero vectors recomputed.
- **SC-007**: Search continues to return results with no LLM or embeddings API key configured, and
  the retrieval-only answer still names each match's correct locator.
- **SC-008**: In answers citing several kinds for the same claim, those citations appear together
  on one claim rather than split across separate paragraphs, in at least 80% of the labelled
  multi-kind cases.
- **SC-009**: No user-facing text in the answer path names "videos" as the thing searched when the
  corpus contains papers or decks.
- **SC-010**: Median question-to-answer latency does not increase measurably, since the change
  reorders evidence already retrieved rather than issuing additional retrieval work.

## Assumptions

- The evaluation corpus is a small, hand-built set (one talk, its paper, its deck, plus a few
  unrelated items) rather than a large benchmark. This repository has no test suite, so verification
  is a reproducible run of the committed runner (FR-025) whose observed result is reported, per the
  project's quality gates — not an automated gate.
- "Comparable scores across kinds" means comparable for the purpose of *ordering* the citation
  slate. It does not mean the raw similarity values from the two retrieval branches become
  numerically interchangeable — those remain incomparable and continue to be gated separately.
- The relevance bar referenced throughout is the system's existing notion of a qualifying candidate;
  this feature does not introduce a new user-visible relevance threshold.
- The citation budget stays at its current default size. Enlarging it to make room for more kinds
  is not part of this feature, since it would raise per-question cost.
- Deck slides remain indexed on both branches and papers on one. Indexing papers visually would
  also close the gap but requires re-ingest, which D-001 excludes.
- The answering model's instructions are shared across all providers; wording changes apply
  uniformly rather than per provider.
- No new environment configuration is introduced (D-005), so `.env.example` and the configuration
  module are untouched by this feature.

## Out of Scope

- Renaming or reshaping the citation payload.
- A streaming answer endpoint.
- UI grouping, per-kind filters, or any other interface change.
- Any change to how videos, papers, or decks are ingested, chunked, embedded, or stored.
- Indexing papers on the visual branch, or any other change requiring re-ingest or re-embed.
- Introducing a query router that decides which kinds to search; both branches continue to run
  unconditionally.
- Changing the confidence gate's thresholds or trigger condition.
