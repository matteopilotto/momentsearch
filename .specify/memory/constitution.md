<!--
Sync Impact Report
==================
Version change: (unversioned template) → 1.0.0
Bump rationale: Initial ratification. All placeholder tokens replaced with concrete,
project-specific governance derived from CLAUDE.md ("How to work here" and
"Invariants to preserve").

Modified principles:
  - [PRINCIPLE_1_NAME] → I. Simplicity First
  - [PRINCIPLE_2_NAME] → II. Surgical Changes
  - [PRINCIPLE_3_NAME] → III. Retrieval Stays Keyless (NON-NEGOTIABLE)
  - [PRINCIPLE_4_NAME] → IV. Multi-Tenancy Everywhere (NON-NEGOTIABLE)
  - [PRINCIPLE_5_NAME] → V. Heavy Work Never Runs in the API Process

Added sections:
  - Architectural Constraints (was [SECTION_2_NAME])
  - Quality Gates (was [SECTION_3_NAME])

Removed sections: none

Templates requiring updates:
  ✅ .specify/templates/plan-template.md — Constitution Check gate filled with the
     five concrete principle gates (was a generic placeholder)
  ✅ .specify/templates/spec-template.md — no change needed; contains no
     test-discipline or principle-specific mandates that conflict
  ✅ .specify/templates/tasks-template.md — no change needed; already marks test
     tasks OPTIONAL, consistent with this repo having no test suite
  ✅ .claude/skills/speckit-*/SKILL.md — reviewed; no outdated agent-specific
     references requiring correction
  ✅ CLAUDE.md — constitution derived from it; already consistent, no edits made

Follow-up TODOs: none
-->

# MomentSearch Constitution

## Core Principles

### I. Simplicity First

Write the minimum code that solves the stated problem, and nothing speculative. No features
beyond what was asked, no abstractions for single-use code, no "flexibility" or configurability
that was not requested, no error handling for impossible scenarios. If an implementation could
be half the size, it MUST be rewritten before it lands. A new configuration knob is a change to
both `src/config.py` and `.env.example`; knobs MUST NOT be added unless explicitly requested.

**Rationale**: Every speculative abstraction and unused knob becomes permanent surface area that
future changes must respect. The cheapest code to maintain is the code never written.

### II. Surgical Changes

Touch only what the request requires. Do not "improve" adjacent code, comments, or formatting;
do not refactor what is not broken; match existing style even where a different style would be
preferable. Unrelated dead code MUST be reported, not deleted. Imports, variables, and functions
that *your own* change orphaned MUST be removed. The test every change MUST pass: every changed
line traces directly to the request.

**Rationale**: Mixed-concern diffs hide real changes inside noise, making review and bisection
unreliable. Scope discipline is what makes a diff legible.

### III. Retrieval Stays Keyless (NON-NEGOTIABLE)

CLIP and bge MUST run locally with no API key. Search MUST NEVER require an LLM or embeddings
API key to function. The LLM is used only to write the final cited answer, and `_fallback_answer`
MUST continue to cover the no-LLM case. Any change that makes a retrieval path fail, degrade, or
abstain solely because a key is absent violates this principle.

**Rationale**: Retrieval is the product. Coupling it to a paid third-party key makes the system
unusable for self-hosting and turns an outage or quota limit at a vendor into a total outage here.

### IV. Multi-Tenancy Everywhere (NON-NEGOTIABLE)

Every bucket key (`uploads/{user}/`, `frames/{user}/{video}/`), every Postgres row, and every
Qdrant point MUST be `user_id`-tagged, and every search, upsert, and delete MUST be
`user_id`-filtered. Tenant identity comes from the `X-User-Id` header and from nowhere else.
Qdrant MUST use one shared collection with a tenant payload index — never collection-per-user.
The server MUST pick storage keys, never the client; register MUST re-verify the key prefix and
HEAD the object.

**Rationale**: Tenant isolation only holds if it is unconditional. A single unfiltered query or
client-chosen key is a cross-tenant data leak, and such gaps are invisible in single-user testing.

### V. Heavy Work Never Runs in the API Process

The API process schedules work and returns. Ingest, sampling, embedding, and transcript work MUST
run in the worker via Prefect; the API MUST only call `src/jobs.py::run_deployment`. The write
path MUST stay asynchronous and answer `202` immediately. The WFQ dispatcher runs inside the
worker process, never the API.

**Rationale**: The API serves interactive traffic. Any CPU-bound or multi-minute work in that
process blocks unrelated users' requests and couples request latency to ingest load.

## Architectural Constraints

- **Config is centralized.** All env knobs MUST live in `src/config.py`, documented inline, and
  MUST be mirrored in `.env.example`. `os.getenv` MUST NOT be read anywhere else.
- **Frontend is a single no-build page.** The UI is one `ui/index.html` with no build step. No
  bundler, package manifest, or framework toolchain may be introduced for it.
- **Stateful = rented managed service, stateless = this repo.** Nothing durable is ever stored on
  local disk (the sole exception being `STORAGE_PROVIDER=local` dev mode). Postgres holds the
  video manifest and per-user LLM rows, Qdrant holds vectors, object storage holds raw videos and
  frame thumbnails, and Prefect Cloud is the queue.
- **Deterministic point IDs.** Qdrant point IDs MUST remain `uuid5("{video_id}:{frame_idx}")` so
  re-runs overwrite rather than duplicate. Payloads stay trimmed to filter/display fields; titles
  and URLs join from Postgres at answer time.
- **Embedding versions are stamped.** `embed_version` and `TEXT_EMBED_VERSION` MUST be written on
  every point so a model upgrade can re-embed in the background. Text-branch model and dimension
  MUST match between indexing and querying.
- **The transcript branch is best-effort.** Missing captions, uploads, or any failure MUST degrade
  to visual-only and MUST NEVER fail the ingest flow.

## Quality Gates

This repository has no test suite and no linter configuration. Tests are therefore OPTIONAL in
specs, plans, and task lists, and MUST NOT be assumed by any workflow. The verification bar every
change MUST clear is:

1. The app still boots.
2. `python -m py_compile src/**/*.py` passes.
3. Retrieval or ingest changes additionally require an actual run — `python examples/quickstart.py`,
   or an `/api/ask` call against a seeded index — with the observed result reported.

Work is goal-driven: success criteria MUST be defined before coding, and the change is not done
until those criteria are verified. Multi-step work MUST state a brief plan in the form
`step → verify: check`. "Fix the bug" is not a goal; "reproduce it, then show the reproduction no
longer fires" is.

Changes MUST be made on a branch off `main`, named `<type>/<short-kebab-summary>` with type drawn
from `feat`, `fix`, `docs`, `refactor`, `perf`, or `chore`. Commits MUST be small and scoped to one
concern each. Commit messages and PR descriptions MUST NOT contain `Co-Authored-By` or
"generated with" trailers, even when a plan document or template instructs otherwise.

## Governance

This constitution supersedes conflicting practices, defaults, and generated plan content. When a
template, tool, or generated artifact conflicts with a principle here, the principle wins and the
artifact MUST be corrected.

**Amendment procedure**: Amendments are made by updating this file, recording the change in the
Sync Impact Report at its top, and propagating the change to `.specify/templates/plan-template.md`,
`.specify/templates/spec-template.md`, `.specify/templates/tasks-template.md`, and `CLAUDE.md` in
the same change set.

**Versioning policy**: Semantic versioning applies. MAJOR for backward-incompatible governance or
principle removals and redefinitions; MINOR for a new principle or section, or materially expanded
guidance; PATCH for clarifications, wording, and non-semantic refinements.

**Compliance review**: Every plan MUST pass the Constitution Check gate before Phase 0 research and
again after Phase 1 design. Violations of Principles III and IV are blocking and MUST NOT be waived.
Violations of any other principle MUST be recorded in the plan's Complexity Tracking table with the
specific need and the simpler alternative that was rejected; unjustified complexity is grounds for
rejecting the plan. `CLAUDE.md` remains the runtime development guidance for day-to-day work.

**Version**: 1.0.0 | **Ratified**: 2026-07-26 | **Last Amended**: 2026-07-26
