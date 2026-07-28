# Quickstart: validating slide decks end to end

**Feature**: [spec.md](./spec.md) | **Plan**: [plan.md](./plan.md) | **Contracts**: [contracts/](./contracts/)

This repo has no test suite (constitution → Quality Gates), so acceptance is an **actual run** with
the observed output recorded. Every scenario below maps to a Success Criterion. Run them in order:
§1 is the gate for everything after it.

---

## 0. Prerequisites

```bash
cp .env.example .env          # DATABASE_URL + PREFECT_API_URL/KEY are the only required knobs
docker compose up --build     # API on :8000, worker, clip service, seed gate
docker compose logs -f worker # keep this open — every stage prints here
```

The worker image must contain **LibreOffice** (PPTX → PDF, R-002). Confirm before anything else,
or every PPTX scenario fails for an uninteresting reason:

```bash
docker compose exec worker soffice --version      # expect: LibreOffice 7.x …
docker compose exec worker python -c "import pypdfium2, pypdf; print('render+parse ok')"
```

Shell helpers used throughout:

```bash
API=http://localhost:8000
AUTH="Authorization: Bearer $ADMIN_TOKEN"     # omit both if ADMIN_TOKEN is unset (dev)
U="X-User-Id: alice"
JSON="Content-Type: application/json"
```

**Fixtures you need** (any real files will do; record which you used):

| Fixture | What it must be |
|---|---|
| `DECK_PDF_URL` | a public `http(s)` PDF slide deck, ≥ 30 slides, with the answer to one question on ≥ 3 well-separated slides |
| `deck.pptx` | a local PPTX with the **same content** as `DECK_PDF_URL` (export one from the other) |
| `image-deck.pdf` | a deck whose slides are pictures with ~no extractable text |
| `PAPER_URL` | any PDF paper (feature 001 fixture) |
| a YouTube URL | any indexed video covering the same topic |

**Verification bar for every code change**, independent of the scenarios:

```bash
python -m py_compile src/**/*.py && echo "compile ok"
curl -s $API/api/health   # app still boots
```

---

## 1. Register a deck of each format and watch it index — SC-001, SC-002, SC-011

### 1a. By URL (PDF)

```bash
time curl -s -X POST $API/api/videos -H "$AUTH" -H "$U" -H "$JSON" \
  -d "{\"kind\":\"deck\",\"url\":\"$DECK_PDF_URL\"}"
```

**Expect** `{"video_id":"dk_…","status":"pending"}` and **`real` well under 1s** (SC-001). Confirm
in the worker log that nothing was fetched during the request — the first deck line must appear
only after the dispatcher admits it.

### 1b. By upload (PPTX) — presign → PUT → register

```bash
PRE=$(curl -s -X POST $API/api/videos/presign -H "$AUTH" -H "$U" -H "$JSON" -d '{
  "filename":"deck.pptx",
  "content_type":"application/vnd.openxmlformats-officedocument.presentationml.presentation",
  "size":'$(stat -f%z deck.pptx)'}')
echo "$PRE"                       # note: the KEY is server-chosen (Principle IV)

# PUT the bytes with exactly the headers returned, then:
curl -s -X POST $API/api/videos -H "$AUTH" -H "$U" -H "$JSON" \
  -d "{\"kind\":\"deck\",\"video_id\":\"$(jq -r .video_id <<<"$PRE")\",\"key\":\"$(jq -r .key <<<"$PRE")\"}"
```

**Expect** `202` + `pending`. A presign that returns `415` means `ALLOWED_UPLOAD_TYPES` was not
widened (R-011).

### 1c. Poll both to `indexed`

```bash
watch -n2 "curl -s $API/api/videos -H '$U' | jq '.videos[] | {id,kind,status,frame_count,error}'"
```

**Expect** for each deck: `kind: "deck"`, statuses walking `pending → queued → fetching → sampling
→ embedding → indexed`, a non-null `frame_count` equal to the slide count, `error: null`
(SC-002). **No status value you have not seen before** (FR-007).

**Record**: both `frame_count` values. They must match each other for the same content (SC-011).

### 1d. Auth and listing

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST $API/api/videos -H "$U" -H "$JSON" \
  -d '{"kind":"deck","url":"https://example.org/x.pdf"}'      # no bearer → 401
curl -s $API/api/videos -H "$U" | jq '.videos | length'        # unchanged by the 401 attempt
```

---

## 2. One question, three kinds of citation — SC-003, SC-004, SC-005, SC-006

With the deck, `PAPER_URL`, and a YouTube video all `indexed` for `alice`:

```bash
curl -s -X POST $API/api/ask -H "$U" -H "$JSON" \
  -d '{"question":"<a question all three cover>"}' | jq '{
    answer,
    cites: [.citations[] | {n,kind,title,slide,page,timestamp,ms,media_url,thumbnail,modalities,score}]}'
```

**Check, one by one:**

| Check | Criterion |
|---|---|
| citations include `kind:"video"`, `kind:"paper"`, **and** `kind:"deck"` in one ranked list | SC-006 |
| every deck citation has a non-null integer `slide` | SC-003 |
| every deck citation has `ms: null`, `timestamp: null`, `media_url: null` | **SC-005** |
| every deck citation has a non-null `thumbnail` | SC-010 |
| at most **3** citations share one deck `video_id` | SC-006 |
| no `[n]` in `answer` exceeds the number of citations | SC-004 |

**Slide-distinct citations (SC-003)** — ask the question whose material sits on ≥ 3 well-separated
slides:

```bash
curl -s -X POST $API/api/ask -H "$U" -H "$JSON" -d '{"question":"<the 3-slide question>"}' \
  | jq '[.citations[] | select(.kind=="deck") | .slide]'
```

**Expect** ≥ 3 **distinct** slide numbers (up to the cap of 3), never one collapsed citation, and
no repeated slide number.

**Grounding (SC-004)** — verify each returned `slide` against the point that produced it. Open the
citation's `thumbnail` and confirm it is the slide the excerpt came from; the slide number must
never be something the model wrote. Record the observed pairs.

**LLM labelling (SC-005 second half)** — in the worker/API log for this call, the moment labels
handed to the model must read `slide N of "<title>"`, never `@ 00:00`.

---

## 3. Both branches, and the no-key path — SC-007, SC-008, SC-010, SC-012

### 3a. Image-only deck indexes and retrieves (SC-012)

Register `image-deck.pdf` (upload flow), poll to **`indexed`** — *not* `failed`, the deliberate
divergence from a paper (D-010). Then ask about something visible only in a picture and confirm at
least one citation from it comes back.

### 3b. Keyless run (SC-007) — the constitutional gate

```bash
# unset LLM_API_KEY / LLM_BASE_URL, and TEXT_EMBED_PROVIDER back to fastembed; also ensure
# no per-tenant model row: curl -X DELETE $API/api/llm -H "$AUTH" -H "$U"
docker compose up -d --force-recreate api worker
```

Re-ingest a deck and ask a question. **Expect**: the deck reaches `indexed`, citations come back,
the answer is the retrieval-only `_fallback_answer` summary, and **zero** slides were captioned
(no caption lines in the worker log). Nothing may fail because a key is absent.

### 3c. Caption honesty (SC-008)

With a model configured and a deck holding both text-rich and sparse slides:

```bash
docker compose logs worker | grep -i caption      # expect: only sparse slides, ≤ 20 per deck
curl -s -X POST $API/api/ask -H "$U" -H "$JSON" -d '{"question":"<about a sparse slide>"}' \
  | jq -r '.citations[] | select(.kind=="deck") | .transcript'
```

**Expect** every caption-derived excerpt to begin with `Slide image description (generated):` —
in the JSON, in the UI card, and in the LLM label. **0%** may appear as an unmarked verbatim quote.

### 3d. Single-branch citations (SC-010)

Craft one question that matches a slide **only by its text** and another that matches **only by its
image** (check `modalities` in the response to confirm which branch fired):

| Case | `modalities` | Expect |
|---|---|---|
| text-only hit | `["text"]` | `transcript` non-null **and** `thumbnail` = that slide's correct image (never empty, never another slide's) |
| image-only hit | `["frame"]` | `thumbnail` present, `transcript` **null**, citation reads correctly without an excerpt |
| both branches | `["frame","text"]` | one citation, `score` = sum of the two branch scores with **no** ×1.5 boost (D-009/FR-032) |

Open the card in the UI at `$API/` for each — the visual half of SC-010.

---

## 4. Fair scheduling — SC-013

```bash
# .env: DISPATCH_MAX_INFLIGHT=2, then recreate the worker
for i in $(seq 1 20); do
  curl -s -X POST $API/api/videos -H "$AUTH" -H "X-User-Id: tenantA" -H "$JSON" \
    -d "{\"kind\":\"deck\",\"url\":\"$DECK_PDF_URL?i=$i\"}" >/dev/null
done
curl -s -X POST $API/api/videos -H "$AUTH" -H "X-User-Id: tenantB" -H "$JSON" \
  -d '{"url":"<a YouTube URL>"}'
docker compose logs -f worker | grep dispatch
```

**Expect**: tenantB's video is admitted within the **first 2 dispatch rounds** — not after 20 decks
— and every `[dispatch] admitted … (n/2 in flight)` line reports `n ≤ 2`, with in-progress decks
counted (SC-013). **This requires no new code**; a failure here is a regression, not a gap.

---

## 5. Idempotence, deletion, tenancy — SC-014, SC-015

```bash
# baseline counts
curl -s $API/api/videos/$DECK_ID -H "$U" | jq .frame_count
# count points + images however your Qdrant/bucket is reachable, then:
curl -s -X POST $API/api/videos/$DECK_ID/retry -H "$AUTH" -H "$U"
```

**SC-014**: after the re-run, points in **both** collections and objects under
`frames/alice/$DECK_ID/` are the **same count** as before — zero duplicates.

```bash
curl -s -X DELETE $API/api/videos/$DECK_ID -H "$AUTH" -H "$U"
curl -s -X POST $API/api/ask -H "$U" -H "$JSON" -d '{"question":"<the deck question>"}' \
  | jq '[.citations[] | select(.video_id=="'$DECK_ID'")] | length'     # expect 0
```

**SC-015**: zero citations from it, its manifest row gone, `frames/alice/$DECK_ID/` empty, and its
uploaded object deleted. A thumbnail URL from a pre-deletion answer must no longer serve bytes.

**Tenancy (FR-043)**: repeat the ask as `X-User-Id: bob` and confirm **zero** citations from
alice's deck, and that alice's slide image keys are unreachable for bob.

---

## 6. Failure modes — SC-016, SC-017

Register each, poll to terminal state, record the `error` string. Every one must be terminal,
distinguishable, human-readable, and leave **zero** indexed points and **zero** slide images.

| Input | Expected `status` / `error` |
|---|---|
| 404 URL | `failed` — `unreachable source: HTTP 404` |
| an HTML page URL | `failed` — `not a slide deck: content-type text/html` |
| a `.jpg` URL | `failed` — `not a slide deck (expected PDF or PPTX)` |
| password-protected PDF | `failed` — `PDF is encrypted or permission-restricted` |
| PPTX with `soffice` removed from the image | `failed` — `PPTX conversion unavailable: …` — and **never** silently text-only (FR-015) |
| a 0-page PDF | `failed` — `PDF has no pages` |
| a 501+ slide deck | `failed` — `PDF has 501 pages; the limit is 500`, **zero** points and images (**SC-017**) |
| a deck no slide of which renders | `failed` — `no slide could be rendered` |
| re-registering an already-indexed deck | `skipped` — `duplicate of <id>` |

Also confirm the partial cases *do not* fail: one slide whose text extraction fails still indexes
(carried by its image), and one slide that fails to render leaves the rest indexed and that slide
uncited (never with a placeholder or another slide's image).

---

## 7. No regression for existing libraries — SC-009

The most important scenario. **Capture the baseline before implementing.**

```bash
# BEFORE the change, on a library with videos + papers and NO decks:
for q in "<q1>" "<q2>" "<q3>"; do
  curl -s -X POST $API/api/ask -H "$U" -H "$JSON" -d "{\"question\":\"$q\"}" \
    | jq -c '[.citations[] | {n,kind,video_id,page,ms,score}]'
done > /tmp/before.jsonl

# AFTER the change, same library, same questions:
… > /tmp/after.jsonl
diff /tmp/before.jsonl /tmp/after.jsonl && echo "SC-009 OK — identical citations, identical order"
```

**Expect an empty diff.** Video moments' `FUSION_WINDOW_S` time-window grouping and paper behaviour
must be byte-identical. A non-empty diff means the `_fuse()` generalization (R-010) changed the
video predicate and must be corrected before anything else is accepted.

---

## Recording results

For each scenario record: the command, the observed JSON/log excerpt, and pass/fail. Paste the
SC-003 slide list, the SC-005 deck-citation fields, the SC-007 keyless run, and the SC-009 diff
verbatim — those four are the ones a reviewer cannot re-derive from the code.
