---
kind: domain
domain: frontend-auth
status: active
goal: Ship Clerk-based frontend auth for ai-cash-recovery (#11 app shell + sign-in, #4 e2e login
  spec + session helper) in dependency order via Orca-orchestrated Codex workers, so the frontend
  screen issues (#12-15, #22) and the QBO OAuth-consent step blocking #44/#45's live-sandbox
  verification are unblocked.
cadence: manual
---

# frontend-auth — build the Clerk login/shell so the app can actually be logged into

Consumes: GitHub issues in `ledgercross-team/ai-cash-recovery` (issue body is the spec, fetched
fresh via `gh issue view <n>` before each dispatch). Produces: one merged PR per issue, landed in
dependency order, plus a Timeline entry here per issue shipped. Runs via Orca `/orchestration`
(`orca orchestration worker-start --agent codex`), one worker at a time since #4 needs #11's
Clerk app shell to exist on `main` before it can build the login-spec/session helper against it.

## Current focus
Dispatching #11 (`feat(frontend): app shell, Clerk sign-in, navigation`) first — it was
unblocked mid-session once its stated blocker #3 turned out to already be closed (split into
#42/#43, both merged via [[project-ai-cash-recovery-foundation-chain]]). #4 (`feat(e2e): Clerk
login spec + session helper`) is blocked by #11 and queued until #11 merges to main.

This loop exists because #44's (QBO sync) live-sandbox acceptance criterion needs a human to
click "Connect QuickBooks" and complete Intuit's OAuth consent in a real browser session — which
needs a working login. Clerk keys (`NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY`, `CLERK_SECRET_KEY`) were
set in Doppler this session, but the frontend had zero Clerk integration (no `@clerk/nextjs`
dependency, no sign-in page) — that gap is what #11/#4 close.

## Backlog
- [ ] #11 — app shell, Clerk sign-in, navigation (parent #38) — dispatched, in progress
- [ ] #4 — e2e Clerk login spec + session helper (`@clerk/testing`) — blocked by #11, do not
      dispatch until #11 is merged to main (implements the currently-stubbed
      `e2e/helpers/session.ts`, which throws on purpose until this lands)
- [ ] Once #11 lands: revisit [[project-ai-cash-recovery-foundation-chain]]'s #44 PR #75 —
      log in as the seeded dev admin, click "Connect QuickBooks," complete Intuit sandbox
      consent, and re-run the worker's live-sandbox verification to close its one open
      acceptance-criterion gap

## Evidence & analysis
None yet.

## Metrics
`metrics/` — not wired up yet.

## Timeline
