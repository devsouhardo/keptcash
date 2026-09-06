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
- [ ] #32 — $ recovered attribution + `GET /analytics`. Wave 1, in flight.
- [ ] #33 (tracking parent) — split: #60 pgai infra (wave 1), #61 extraction (wave 1),
  #62 hybrid retrieval (wave 2).
- [ ] #34 (tracking parent) — split: #63 payments UI (wave 1), #64 analytics UI (wave 2),
  #65 audit + agent activity (wave 1).
- [ ] #35 (tracking parent) — split: #66 eval runner (wave 1), #67 injection suite + CI (wave 2).
- [ ] #36 — reconstruction test from `audit_log` + `agent_runs`. Wave 2.
- [ ] #37 — §17 acceptance e2e against real QBO sandbox + Gmail. Last.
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
