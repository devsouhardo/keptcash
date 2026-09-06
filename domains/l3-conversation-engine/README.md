---
kind: domain
domain: l3-conversation-engine
status: active
goal: Ship M3 (epic #40) — a sent collection email round-trips through a real reply, gets
  classified, and drives the case forward (promise recorded, cadence advanced, or disputed),
  with every step proven against the running stack.
cadence: manual
---

# l3-conversation-engine — send, receive, classify, follow up

Consumes: milestone 3 issues under epic #40, in dependency order — #24 (split #52 → #53) → #25 →
#26 (split #54 → #55) → #27 (split #56 → #57) → #28 → #29 → #30 (issue body is the spec, fetched
fresh via `gh issue view <n>`). Builds on the case lifecycle from [[l2-case-engine]] (draft →
AWAITING_APPROVAL → CONTACTED is where this loop picks up) and the tenant Gmail OAuth connection
from foundation-chain (#9, closed). Produces: one merged PR per (sub-)issue, evidence in
`evidence/`, a Timeline line per run.

## Current focus
**#24 and #25 both closed** — #52 (PR #110, `e4e964a`), #53 (PR #111, `3e753b5`), #25 (PR #112,
`e392c42`) all merged, CI green throughout. M3's Gmail send/bounce/reply plumbing is done, and the
[[contacts-table-never-populated]] gap it surfaced is fixed too (#113, PR #114, in [[qbo-sync]]).
**#26 (reply classification) is now fully unblocked**: GitHub Actions billing, the GCP/Vertex
billing hold, and (as of 2026-09-06) Application Default Credentials on this machine are all
resolved — a real live call through `backend/app/ai/llm.py`'s exact client returned a genuine
Gemini response. Next: dispatch #26, split into #54/#55 same as #24 was.

## Constraints this loop must respect
- Golden rule 6 is this loop's whole point: inbound email/attachments are untrusted data, quoted
  via `quote_untrusted`, never interpreted as instructions — #25 stores raw, #26 is the only
  consumer that touches an LLM with it.
- **No live Gmail sandbox OAuth tokens on this machine** — they live on the M1 machine (same gap
  already known for QBO, see [[qbo-sync]] and [[l2-case-engine]]). Unit tests (MockTransport) must
  be fully proven regardless; live e2e (`email-loop.spec.ts`, `requireSandbox()`) will honestly
  report blocked-not-faked until credentials land here, per `docs/VERIFICATION.md`.
- One shared stack (ports 5433/8000/3000) — orchestration workers each get their own worktree so
  their `dev-local` stacks don't collide, but only one truth for `main`.
- **Correction (2026-09-06): "no Doppler/.env credentials on this machine" was wrong.** Every
  worker this loop dispatched (#52/#53/#25/#113) reported `cd e2e && pnpm test` failing for lack
  of credentials — but `e2e`'s `test` script is a bare `playwright test`, not wrapped in
  `doppler run --`, so the failure was a missing command prefix, not missing secrets. Doppler
  (`keptcash`, config `dev`) has real values for everything actually needed; verified by running
  `doppler run -- pnpm exec playwright test` and getting 11/11 non-sandbox-gated e2e tests green,
  plus the backend's own `RUN_LIVE=1 pytest -m live` smoke test green. Future dispatch briefs for
  this loop should NOT repeat the "no e2e credentials" caveat — the real remaining gaps are
  [[contacts-table-never-populated]] (fixed) and no live Gmail/QBO **sandbox** OAuth token, which
  is a different, still-real gap (see above).

## Backlog
- [x] #24 (tracking parent, closed) — split below, both merged.
  - [x] #52 — **PR #110**, merged (`e4e964a`). Gmail send handler + per-domain throttle.
  - [x] #53 — **PR #111**, merged (`3e753b5`). Bounce detection + contact flagging.
- [x] #25 — **PR #112**, merged (`e392c42`). Gmail reply ingestion + case threading.
- [ ] #26 (tracking parent, split: #54 reply classifier, #55 label routing). Blocked on #25.
- [ ] #27 (tracking parent, split: #56 record_promise, #57 promise watcher). Blocked on #26.
- [ ] #28 — collection cadence scheduler.
- [ ] #29 — disputes: flag, queue, resolve.
- [ ] #30 — frontend: communications + disputes screens.

## Evidence & analysis
`evidence/` — none yet (live e2e stays blocked; see Current focus).
[[contacts-table-never-populated]]

## Metrics
`metrics/` — none yet.

## Timeline
2026-09-06 | loop created — scaffolded from the M2-closed handoff in [[l2-case-engine]]. First
real run: dispatched #52 (Gmail send handler + throttle, part 1 of #24) to a Claude Sonnet
high-effort worker via `/orchestration` in a fresh top-level worktree (`issue-52-gmail-send`),
worker_done pending. Plan: #52 → #53 → #25 sequentially, each its own PR.
2026-09-06 | #52 — `send_email` job handler: RFC 2822 build, id-stored-only-after-200, hard
billing-contact guard (`NonContactRecipientError`), per-domain throttle counted from `audit_log`
(no new column) with a non-attempt-burning requeue. 8 MockTransport tests, confirmed red→green.
e2e spec + poll helper written (`tsc --noEmit` clean) but gated by `requireSandbox()`. No
migration needed — verified against real `backend/migrations/` state (latest `0007`), not the
issue's stale numbering, matching #16/#21 precedent. Coordinator independently reran the 8 tests
locally (8/8 green) and reviewed the diff before merging. Found and filed
[[contacts-table-never-populated]]: QBO sync never writes `contacts`, so no case can pass the
send guard on real data regardless of credentials — blocks live proof for #52, #53, and #25/#26
alike. **PR #110 merged (`e4e964a`)**; while checking it, discovered and fixed a stale finding —
reran the PR's failed CI check and found the account-level GitHub Actions billing block (noted in
[[l2-case-engine]]) is now resolved: all 4 jobs (backend/frontend/e2e-typecheck/e2e) passed clean.
2026-09-06 | #53 — `scan_bounces`: matches Gmail delivery-failure DSNs back to sends via
`threadId` == the original send's own message id, flags `contacts.bounced_at` +
`communications.bounced_at` (new column, migration `0008_bounce.sql` — self-corrected from the
issue's stale `0012` guess after checking real migration state), escalates the case via
`transition(..., ESCALATE)`. 6 MockTransport tests, red→green; 220 backend tests total, ruff
clean. DSN content parsed as untrusted text only. **Live-proven against the real dev-local
Postgres**, not just fixtures — seeded rows, ran `scan_bounces` twice, confirmed flag + escalate +
idempotent no-op on rescan, cleaned up after
(`evidence/issue-53-bounce-roundtrip.txt`). Coordinator independently reran the 6 tests (6/6
green) and reviewed the diff. **PR #111 merged (`3e753b5`)**, CI green. **#24 closed** — both
sub-issues done.
2026-09-06 | #25 — `gmail_poll`: re-fetches every thread the tenant owns (an outbound send's own
`gmail_message_id` doubles as its thread id), stores unseen messages as inbound `communications`
rows (`text/plain` preferred, HTML stripped via stdlib `html.parser`, never executed), attachments
as `documents` rows (extraction deferred to #33), idempotent by a `gmail_message_id` existence
check, enqueues `classify_reply` for #26. 6 MockTransport tests, red→green; 226 backend tests
total, ruff clean. No migration needed (reused `communications.sent_body` for inbound text).
**Live-proven against real dev-local Postgres**, matching #53's bar: 3 replies ingested (plain,
HTML, attachment), idempotent rescan confirmed, cleaned up after. Coordinator independently
reran the 6 tests (6/6 green), checked the diff against the real schema (no invented columns),
and confirmed CI green on GitHub before merging. **PR #112 merged (`e392c42`)**, #25 closed. M3's
Gmail send/bounce/reply plumbing (epic #40, first slice) is done.
