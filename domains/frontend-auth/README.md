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
#11 shipped as draft PR #76 — real shell/sign-in code, independently verified, but blocked from
going non-draft by a **Clerk Dashboard setting only the human user can change**: this instance
requires `username` for user creation, which breaks `app.seed_dev` (HTTP 422
`form_data_missing`) and therefore blocks the authenticated round-trip test. The sign-in
screenshot also shows "Continue with Google" is enabled on this Clerk instance, which isn't in
the planning-pack spec (email + password + TOTP only) — worth a deliberate decision, not left as
an accident of Clerk's defaults. #4 stays queued until #11 is merged.

This loop exists because #44's (QBO sync) live-sandbox acceptance criterion needs a human to
click "Connect QuickBooks" and complete Intuit's OAuth consent in a real browser session — which
needs a working login. Clerk keys (`NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY`, `CLERK_SECRET_KEY`) were
set in Doppler this session, but the frontend had zero Clerk integration (no `@clerk/nextjs`
dependency, no sign-in page) — that gap is what #11/#4 close.

## Backlog
- [ ] **User action needed**: Clerk Dashboard -> User & Authentication -> Email, Phone, Username
      -> make Username not required (only email should be required per the planning pack).
      Decide whether to keep or disable "Continue with Google" while there, since it's currently
      on by default and unspecified by the planning pack.
- [ ] #11 — app shell, Clerk sign-in, navigation (parent #38) — draft PR #76 open, independently
      verified (31/31 backend tests, frontend typecheck/build clean, zero `any`, real `/` ->
      `/sign-in` redirect confirmed via curl + screenshot, no AI attribution). Blocked from
      non-draft only by the Clerk dashboard setting above + #4's helper. No source changes
      expected once unblocked — just re-verify and mark ready.
- [ ] #4 — e2e Clerk login spec + session helper (`@clerk/testing`) — blocked by #11 merging,
      not dispatched yet (implements the currently-stubbed `e2e/helpers/session.ts`, which
      throws on purpose until this lands)
- [ ] Once #11 + #4 land: revisit [[project-ai-cash-recovery-foundation-chain]]'s #44 PR #75 —
      log in as the seeded dev admin, click "Connect QuickBooks," complete Intuit sandbox
      consent, and re-run the worker's live-sandbox verification to close its one open
      acceptance-criterion gap

## Evidence & analysis
None yet.

## Metrics
`metrics/` — not wired up yet.

## Timeline
2026-09-01 | test run — dispatched a Codex worker (run_0d5dd1dfc1cd, task_4467fa93d82f) for #11.
It hit `app.seed_dev` failing with Clerk HTTP 422 and asked whether another worker owned the
shared blocker. Coordinator diagnosed it directly against the live Clerk API (two curl probes)
rather than guessing: found (1) `seed_dev.py`'s `@dev.local` emails fail Clerk's real format
validator — fixed and pushed straight to main (commit 8103fde, now `@dev.example.com`, 31/31
tests still green) — and (2) this Clerk instance requires `username` on user creation, a
Dashboard-only setting no API call can flip. Worker rebased onto the fix, proved everything
reachable for real (redirect, dark sign-in screenshot, 401 on unauthenticated API, typecheck,
build, 31 backend tests), and opened draft PR #76 rather than fake the authenticated round-trip.
Coordinator independently re-verified in a scratch worktree (same 31/31 tests, typecheck/build,
zero `any`, curl-confirmed redirect, viewed the actual screenshot) before writing this entry —
not just trusting the worker's self-report. Also noticed via the screenshot that "Continue with
Google" is live on the Clerk instance, unspec'd by the planning pack — flagged for the user to
decide on explicitly. Waiting on the user to flip the Clerk Dashboard username setting before
#11 can go non-draft and #4 can be dispatched.
