---
kind: domain
domain: l4-payments-rag-evals
status: active
goal: Ship M4 (epic #41) — payments match and attribute, the RAG layer cites documents, the
  remaining screens exist, the eval suite gates CI, the case lifecycle reconstructs from the
  logs alone, and the §17 acceptance scenario runs end to end. Green acceptance spec = v1.
cadence: manual
---

# l4-payments-rag-evals — payments, RAG, evals, pilot

Consumes: milestone 4 issues under epic #41, in dependency order — #31 (split #58 → #59) →
#32 → #33 (split #60, #61 → #62) → #34 (split #63, #64, #65) → #35 (split #66 → #67) → #36 →
#37 (issue body is the spec, fetched fresh via `gh issue view <n>`). Builds on the conversation
loop from [[l3-conversation-engine]] (PROMISE_TO_PAY / CONTACTED cases are where payment
matching picks up). Produces: one merged PR per (sub-)issue, evidence in `evidence/`, a
Timeline line per run.

## Current focus
**#31 closed** — #58 (**PR #119**, `6e5f118`) and #59 (**PR #122**, `bec61ab`) merged. Wave 1
of the independent work dispatched in parallel to six Claude general-purpose workers, each in its
own worktree with its own `TEST_DATABASE_URL` and dev-server ports (the shared 5433/8000/3000
stack serves `main` and is coordinator-owned): #32, #60, #61, #63, #65, #66. Wave 2 once those
land: #64 (needs #32), #62 (needs #60 + #61), #67 (needs #66), #36 (needs #32), then #37 last.

## Constraints this loop must respect
- Backend pytest recreates its test DB's public schema — concurrent workers MUST use distinct
  `TEST_DATABASE_URL` names or they destroy each other's runs.
- `scripts/dev-local.sh db-reset` drops the shared DB including encrypted OAuth tokens
  (`integrations`) that cost a human consent round-trip; #60's image swap must be applied to the
  shared stack via dump → reset → restore, never a bare reset.
- Embeddings are OpenAI (`text-embedding-3-small`, key in Doppler) per the planning pack; the
  LLM stays Gemini on Vertex — evals run against Vertex, never Anthropic.
- #65's acceptance criterion needs agent-run data the API doesn't expose; the coordinator
  authorised a minimal read-only `GET /agent-runs?case_id=` (whitelisted fields only) as a
  first commit on that branch rather than shipping an empty tab.
- Migration numbers in the issue bodies are stale; real next numbers are assigned by the
  coordinator (#32 → `0011`, #60 → `0012`).

## Backlog
- [x] #31 (tracking parent, closed) — split below, both merged.
  - [x] #58 — **PR #119 merged** (`6e5f118`). Exact auto-match + case close.
  - [x] #59 — **PR #122 merged** (`bec61ab`). Unmatched queue API + manual match.
- [x] #32 — **PR #123 merged** (`0c57399`). $ recovered attribution + `GET /analytics`.
- [x] #33 (tracking parent, closed) — split below.
  - [x] #60 — **PR #128 merged** (`bef7680`). pgai vectorizer, vendored SQL install, no image swap.
  - [x] #61 — **PR #125 merged** (`7782ef3`). Text extraction + contract/PO rows + backfill.
  - [x] #62 — **PR #130 merged** (`9a49d90`). Hybrid retrieval, query embedded in Python (no `ai.embed`), evidence wiring into diagnosis + disputes.
- [x] #34 (tracking parent, closed) — split below.
  - [x] #63 — **PR #124 merged** (`bc314b5`). Payments screen.
  - [x] #64 — **PR #129 merged** (`a0a3298`). Analytics screen, div bars, layered e2e.
  - [x] #65 — **PR #127 merged** (`7333e13`). Audit screen + agent activity tab (+ `GET /agent-runs`).
- [x] #35 (tracking parent, closed) — split below.
  - [x] #66 — **PR #126 merged** (`568f225`). Eval runner + golden sets; live money gate RED at 90% (27/30), baseline committed as produced.
  - [x] #67 — **PR #131 merged** (`d380220`). 30-case injection suite, `evals` CI job (paths-filtered, neutral-skips without `GCP_SA_KEY`; needed `pull-requests: read` for the filter). Live: 8/30 red, no state/money action fires.
- [x] #36 — **PR #134 merged** (`ef01060`). Two instrumentation gaps fixed: `qbo_synced` and `recovery_attributed` audit rows.
- [ ] #37 — §17 acceptance e2e. In flight. **Live proof blocked**: `integrations` is empty on this machine (no QBO, no Gmail connection) and Doppler has no `E2E_GMAIL_TEST_REFRESH_TOKEN` / `E2E_QBO_REFRESH_TOKEN`; needs human OAuth consents.
- [ ] #132 — classifier prompt: money gate 90% + forged payment notices labelled PAYMENT_CONFIRMED (filed from #66/#67 live runs).
- [ ] #133 — grounding checker accepts wrong-currency amounts (filed from #67, three strict xfails).
- [ ] #41 epic — closes when every line above is checked.

## Evidence & analysis
`evidence/issue-58-exact-match.txt`, `evidence/issue-59-manual-match-api.txt`.

## Metrics
`metrics/` — none yet.

## Timeline
2026-09-06 | loop created + first run — #58/#59 were built and verified in a prior session but
never shipped. Rebased `feat/31a-exact-match` onto post-#28/#29 `main` (one `worker.py`
registration conflict, kept both), full suite 299 green (three `test_cadence` failures on the
first run were the freshly started shared worker firing `run_cadence` against test rows, not the
branch — passed twice after), CI green, **PR #119 merged**. Rebased `feat/31b-manual-match`
on top, 305 green, opened + merged **PR #122**. Closed #31. Dispatched wave 1 (#32, #60, #61,
#63, #65, #66) in parallel with per-worker test DBs and ports.
2026-09-06 | wave 1 landed — #32 (PR #123), #63 (PR #124), #61 (PR #125), #66 (PR #126), #65
(PR #127), #60 (PR #128) all merged, CI green on each. Three workers died mid-task on the
account's session rate limit and were resumed in place after the reset with no lost work. #125's
first e2e run failed only in setup-uv's post-job cache prune (all 15 specs passed); rerun green.
#127 never triggered CI on open or close/reopen; a rebase + force-push did. Findings: Doppler
`dev` has an EMPTY `OPENAI_API_KEY` (stg/prd hold one) so the live vectorizer proof loud-skips
until a human sets it; `tests/test_dev_db_isolation.py` errors at collection whenever
`TEST_DATABASE_URL` is set explicitly (pre-existing, workers ran with `--ignore`); the eval
runner's live money gate is red (schedule-vs-approval and refusal-vs-dispute confusions) and is
reported, not patched. Shared dev DB migrated through 0012 and the vectorizer container started.
User switched the loop to strictly one issue at a time: #64 → #62 → #67 → #36 → #37.
2026-09-07 | sequential run — #64 (PR #129), #62 (PR #130), #67 (PR #131), #36 (PR #134) merged
one at a time; parents #33, #34, #35 closed. #67's evals job first failed in CI because
`dorny/paths-filter` needs `pull-requests: read`; fixed on the branch. #36 needed two audit
additions (qbo sync, recovery attribution) and its deliberate-break experiment fails naming the
missing step. Filed #132 (classifier prompt) and #133 (grounding currency) from the red live
evals. #37 dispatched; its live run is blocked on QBO + Gmail sandbox connections that only a
human can create. Two more rate-limit cutoffs (session limit) hit workers mid-task; resumed or
relaunched with no lost work.
