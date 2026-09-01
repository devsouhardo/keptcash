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
#11 (PR #76) is **ready for review**, full authenticated round-trip proven for real (screenshot:
`API connected · admin@dev.example.com · org:admin`). Getting there required clearing a chain of
five separate blockers, only two of which were actually inside #11's scope. #4 can now be
dispatched — #11's shell/middleware exists on `feat/11-shell` (not yet merged to `main`; PR is
ready but unmerged pending review) and the Clerk environment is now genuinely working end to end.

This loop exists because #44's (QBO sync) live-sandbox acceptance criterion needs a human to
click "Connect QuickBooks" and complete Intuit's OAuth consent in a real browser session — which
needs a working login. Clerk keys (`NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY`, `CLERK_SECRET_KEY`) were
set in Doppler this session, but the frontend had zero Clerk integration (no `@clerk/nextjs`
dependency, no sign-in page) — that gap is what #11/#4 close.

## Backlog
- [x] Clerk Dashboard: Username not required, Organizations enabled, custom role keys
      (`org:staff`/`org:manager`/`org:admin`) fixed, Device Trust disabled, Google sign-in
      disabled — all done this session.
- [x] `CLERK_FRONTEND_API_URL` / `CLERK_AUTHORIZED_PARTIES` set in Doppler (were never
      configured; `backend/app/auth.py` hard-required the former with no documented default).
- [ ] #11 — app shell, Clerk sign-in, navigation (parent #38) — **PR #76 ready for review**,
      not yet merged. Full authenticated round-trip independently proven (real password sign-in,
      dashboard renders, `API connected · admin@dev.example.com · org:admin`). Merge is a human
      decision, not automatic per this repo's standing rule.
- [ ] #4 — e2e Clerk login spec + session helper (`@clerk/testing`) — now unblocked to dispatch
      once #11 merges (implements the currently-stubbed `e2e/helpers/session.ts`). Heads up for
      whoever builds it: running the backend pytest suite against the shared local Postgres
      wipes the `tenants`/`roles`/`users` mirror rows (some test teardown isn't tenant-scoped) —
      re-run `app.seed_dev` after any pytest run and before driving the app manually, and design
      #4's spec ordering so it doesn't run interleaved with backend test runs against the same DB.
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
decide on explicitly.

2026-09-01 | full unblock — user fixed Username-required, then Clerk returned
`organization_not_enabled_in_instance` (Organizations wasn't on at all); user enabled it,
choosing "Membership required" per coordinator's read of `backend/app/auth.py` hard-requiring
`org_id` in every session. User's first custom-role attempt produced wrong keys (`org:org_admin`
instead of `org:admin` — typed the prefix into the Name field, which Clerk re-slugified); fixed
after the coordinator listed the live `/v1/organization_roles` and pointed at the exact
mismatch. `app.seed_dev` then ran clean end to end. Coordinator drove a real Playwright sign-in
(borrowing `@clerk/testing`'s token helper transiently, never committed, since raw automation
gets stuck on Clerk's bot-protection step) and hit a genuinely new wall: Clerk's "Device Trust"
attack-protection feature (shipped Nov 2025) demanded an email code for the "new device" —
undeliverable to `@dev.example.com`. Found the exact Dashboard toggle (Attack Protection ->
Device Trust -> disable) via a web search rather than guessing, user disabled it, and the sign-in
finally completed — but the dashboard then showed "API unavailable": the backend's
authenticated-call criterion still wasn't proven.

Root-caused that last piece directly: decoded the real session JWT and found Clerk's actual
default token nests org claims as `"o": {"id", "rol"}` with an unprefixed role, not the flat
`org_id`/`org_role` claims `backend/app/auth.py` (issue #42, already merged) expected — meaning
**every authenticated request against a real Clerk instance had been silently 401ing since #42
landed**, invisible until now because all existing tests mocked the old flat shape. Fixed with
TDD (new test `test_valid_clerk_session_with_nested_org_claim` proven red then green) and pushed
directly to main (commit 49991f8, 32/32 tests). One more gap surfaced after that:
`CLERK_FRONTEND_API_URL`/`CLERK_AUTHORIZED_PARTIES` were never in Doppler at all (undocumented in
`docs/SETUP.md`) — derived the correct issuer from the publishable key's base64 payload, set
both. Also hit a red herring worth recording: running the backend pytest suite against the
shared local Postgres between verification steps silently wiped the `tenants`/`roles`/`users`
mirror rows (non-tenant-scoped test teardown) — cost one debugging cycle before re-running
`app.seed_dev` fixed it; noted in the Backlog for #4.

Final proof: real password sign-in as the seeded admin, full dashboard render, nav, org
switcher, and `API connected · admin@dev.example.com · org:admin` — screenshotted
(`evidence/issue-11-authenticated-dashboard.png`). Updated PR #76's body with the completed
acceptance criteria and marked it ready for review (`gh pr ready 76`) — still unmerged, per this
repo's standing no-auto-merge rule. #4 is now unblocked to dispatch.
