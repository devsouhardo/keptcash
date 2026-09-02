---
kind: domain
domain: l2-case-engine
status: active
goal: Ship M2 (rung L2) — an overdue invoice flows NEW → AWAITING_APPROVAL with an evidence-linked, grounded draft a human can edit and queue-send; every step proven against the running stack.
cadence: manual
---

# l2-case-engine — state machine, diagnosis, grounded drafts, approval

Consumes: milestone 2 issues, in dependency order — #16 → #17 → #18 → #48 → #49 → #50 → #51 →
#21 → #22 → #23 (epic #39; the issue body is the spec, fetched fresh via `gh issue view <n>`).
Builds on the tenancy/audit/queue foundation from [[foundation-chain]] and the synced invoices
from [[qbo-sync]]. Produces: one merged PR per issue, evidence in `evidence/`, a Timeline line
per run.

## Current focus
#17 case opener — PR open. Next: #18 LLM abstraction.

## Constraints this loop must respect
- Golden rules 3 and 4 are this loop's whole point: the LLM writes prose and labels only, and
  state moves only through `app.engine.state.transition()` (trigger-enforced since migration 0006).
- One shared stack (ports 5433/8000/3000); stack-bound verification is serial.
- This machine's dev database has **no QBO/Gmail tokens** (they live on the M1 machine), so live
  sync evidence is not reproducible here; case-engine evidence uses seeded rows instead.

## Backlog
- [x] #16 — **PR #95**, merged. State machine + DB guard.
- [x] #17 — case opener + `GET /cases` / `GET /cases/{id}`. Branch `feat/17-case-opener`.
- [ ] #18 — LLM provider abstraction.
- [ ] #48 / #49 — rule-based, then LLM-fallback diagnosis (#19 parent).
- [ ] #50 / #51 — grounding checker, then draft pipeline (#20 parent).
- [ ] #21 — approval APIs.
- [ ] #22 — case queue + detail UI.
- [ ] #23 — approval UI.

## Evidence & analysis
`evidence/issue-16-state-guard.txt` — raw `UPDATE collection_cases SET state` rejected on the dev db.
`evidence/issue-17-cases-api.txt` — authed `GET /cases` + detail returning the case the real worker opened.

## Metrics
`metrics/` — none yet.

## Timeline
2026-09-02 | #16 — §10 table transcribed as `TRANSITIONS` + 13-event enum; 38 table-driven tests
(every allowed edge, a denied edge per state, trigger rejection as both admin and tenant role,
flag does not leak past `transition()`, audit row per move). Migration numbered 0006 (the issue
said 0007; there is no 0006). Pre-existing, unrelated: `test_qbo_sync` has two tests that enqueue
and claim inside one transaction (`run_at` = Python now > transaction `now()`), red on clean
`main` on this machine too.
2026-09-02 | #17 — recurring `open_cases` (10 min/tenant): balance > 0, ≥ `min_days_overdue` (default 3)
past due, no case → insert NEW, audit, enqueue `diagnose_case`, `transition(DIAGNOSED)`. Customers with
an open dispute are skipped and listed in `integrations.sync_health.open_cases_skipped`. `GET /cases`
(state filter + per-state counts, oldest-then-largest order) and `GET /cases/{id}`. Proven on the dev
stack: seeded one overdue invoice, enqueued one job, the real worker opened the case; authed API
returned it.
