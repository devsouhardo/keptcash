---
kind: domain
domain: l1-screens
status: active
goal: Ship the L1 "See" product surface — the screens an AR team actually opens (dashboard, invoices, integrations/sync-health) plus the MFA policy that guards them — each proven against the running app, never just against a passing build.
cadence: manual
---

# l1-screens — the read-only product surface

Consumes: GitHub issues #12, #13, #14 and the #15 sub-issues #46/#47 (issue body is the spec,
fetched fresh via `gh issue view <n>`), reading from the APIs that [[foundation-chain]] and
[[qbo-sync]] already landed. Produces: one merged PR per issue, screenshot/JSON evidence in
`evidence/`, and a Timeline entry per run.

Split off from [[foundation-chain]] because this is the first workstream whose correctness is
**visual and layered** — a screen can render confidently while showing numbers the API never
returned. Every screen issue here therefore carries the same shape of proof: fetch the API in the
same spec and assert the rendered text matches it.

## Current focus
Wave 1 merged (#12, #14, #46 all closed). Wave 2: **#13 is green in PR #91**, ready to merge.
**#47 is at 12/13 specs green in draft PR #92**, and everything is now blocked on ONE Clerk
setting: MFA is set to **required**, so an unenrolled user is forced to `/sign-in/tasks/setup-mfa`
and can never reach the app. That breaks every authenticated spec everywhere — local `main` AND
CI on every branch (#91 went green -> red with no relevant code change). Fix: set Clerk MFA to
**enabled/optional, not required**.

## Constraints this loop must respect
- **One shared stack.** `scripts/dev-local.sh` hardcodes ports 5433/8000/3000 and there is no
  per-worktree offset, so parallel workers cannot each run the stack. Implementation parallelises;
  **stack-bound verification (e2e, live driving, evidence) is serialised by the coordinator.**
- **The dev database holds irreplaceable state** — the live QBO and Gmail OAuth tokens, each of
  which cost a human consent round trip. No worker touches it. See
  [[pytest-drops-dev-database]].
- **No repo setup hook is configured** (`setup: ""`), so a fresh worktree has no `.venv`,
  no `node_modules` and no Doppler config until `scripts/dev-local.sh install` runs there.

## Backlog
- [x] #12 — **PR #88**, green. dashboard screen: KPI row + aging bucket bars from one `GET /dashboard`; shared
      `frontend/lib/money.ts` as the ONLY cents→display conversion; empty state points at
      Integrations. Layered e2e assertion. Branch `feat/12-dashboard-ui`.
- [x] #14 — **PR #90**, green. integrations + sync-health screen: per-provider status, connect button, last sync,
      verbatim `sync_health` errors, "Sync now" for manager+ only. Branch `feat/14-integrations-ui`.
- [x] #46 — **PR #89**, green. MFA policy (part 1 of #15): one `require_mfa` dependency, 403 `mfa_required` past a
      `tenants.settings.mfa_grace_days` window, Clerk webhook exempt. Branch `feat/46-mfa-policy`.
- [x] #13 — **PR #91**, green. invoices list + detail. ~~Blocked on #12~~ for `frontend/lib/money.ts`; its own file
      list does not include that util and the issue forbids a second conversion site.
      Branch `feat/13-invoices-ui`.
- [~] #47 — **draft PR #92**, blocked on the Clerk Dashboard MFA setting (see Current focus). Branch `feat/47-mfa-ui`.
- [ ] #15 — parent only; closes when #46 and #47 are both merged. Its hand-rolled pyotp plan is
      superseded: MFA is Clerk's.

## Timeline
2026-09-02 | Wave 1 run — three Claude Sonnet (high) workers dispatched in parallel via Orca
    orchestration, one top-level worktree each; coordinator serialised every stack-bound check.
    All three landed green: #12 PR #88, #14 PR #90, #46 PR #89.
    Findings worth carrying forward:
    - The issues' `frontend/app/(authed)/**` paths do not exist. The shell is `(app)/` with a
      `[screen]` catch-all; static segments resolve ahead of it, so new screens need no change to
      `layout.tsx` or `[screen]/page.tsx`. #13 will hit this too.
    - **Local verification cannot reach the dashboard empty state.** The dev tenant has synced
      invoices, so `total_ar_cents > 0` always takes the populated branch; CI (no QBO connection)
      is the only place the empty branch runs, and it caught two real spec bugs there after local
      runs were green. Treat CI as the empty-state environment, not a formality.
    - #46 enforces inside `current_user` rather than router `dependencies=[...]`, because the
      issue's file list allowed only `auth.py`. Every authenticated route is still covered; the
      Clerk webhook, `/healthz` and the OAuth callbacks are exempt because they never resolve a
      user. Flagged in PR #89 for review.
    - **Dated breakage: ~2026-09-09.** The seeded dev users are `mfa_enrolled = false`, created
      2026-09-02T03:54:38Z, so the 7-day grace expires then and the whole e2e suite goes red at
      once. #47 (Clerk TOTP enrollment) or a raised `mfa_grace_days` clears it first.
    - One unreproduced `qbo-sync.spec.ts` failure right after a `restart web`; passed in isolation
      and in every later full run. Artifacts were cleaned before capture. Watch it.

2026-09-02 | Wave 2 run — #13 and #47 dispatched in parallel (Claude Sonnet high, own worktrees).
    #13 landed green (PR #91). #47 is code-complete but blocked in draft PR #92.
    Findings worth carrying forward:
    - **Clerk cannot enroll TOTP programmatically on this instance.** Probed directly:
      `PATCH /v1/users/{id}` with `totp_secret` -> 422 `form_param_unknown`, and
      `POST /v1/users/{id}/totp` -> 405 with `allow: DELETE`. Clerk's own error points at
      User & Authentication -> Multi-factor. Enabling **Authenticator application** there is the
      hypothesis; if `totp_secret` is still refused after that, fall back to enrolling through
      Clerk's own UI in a one-time setup spec.
    - Because `ensureTotpEnrolled` runs inside `signIn()`, #47 breaks EVERY `authedContext` spec
      while blocked, not just the MFA ones. Do not merge #92 until it is verified.
    - **Verification caught a real defect the tests could not.** #13 rendered "104 days overdue"
      for invoices with a $0.00 balance, while the backend correctly excluded them from every
      aging bucket — the same screen contradicting itself, showing collected money as
      collectable. Fixed to read "Settled". Layered API-vs-DOM assertions passed throughout;
      only looking at the screenshot found it.
    - `_bucket_label` is imported across modules as a private name (metrics.py was out of #13's
      file list). Worth promoting to a public `bucket_label` — a rename plus two call sites.
    - **The first e2e run after `dev-local.sh restart web` is unreliable** (Next compiles routes
      on demand; 48s cold vs 18s warm). Seen twice today, each time a phantom failure in an
      unrelated spec that passed warm. Warm the app before the e2e leg.

2026-09-02 | Clerk MFA enabled -> unblocked enrollment, then broke everything. Sequence worth
    remembering, because the second half is not obvious:
    - Enabling MFA made `PATCH /v1/users/{id}` `{totp_secret}` work (was 422). The e2e TOTP
      helper then passed for real: "an enrolled user completes sign-in with a real computed TOTP
      code" is green, and the guessed accessible name "Enter verification code" was correct.
    - But the setting is **required**, not optional. An unenrolled user is redirected to
      `/sign-in/tasks/setup-mfa` and never reaches the app. Confirmed locally and in CI
      (22x `setup-mfa` in the failing job log). This broke `main` and every open PR.
    - **The two designs fight.** #46 deliberately grants a grace window "so onboarding isn't
      bricked" and #47 shows a banner to not-yet-enrolled users. Both are unreachable if Clerk
      hard-blocks unenrolled sign-in, making our whole policy layer dead code for interactive
      users. Clerk should be **optional**; our graduated policy is the enforcement.
    - Seeded users were left UNENROLLED deliberately: that is the state in which flipping Clerk
      to optional restores everything instantly (`session.ts` re-enrolls on demand for #47).
    - `auth.spec.ts` needed the TOTP step too (it signs in itself, bypassing the helper). Now
      shares one tolerant `completeTotpChallengeIfPresent()` so unenrolled sign-ins don't hang.
    - Retracted: a `checks.sh` "warm the web routes" fix. Tested it and it does nothing — every
      authed route 307s to sign-in without compiling. The real cause of the earlier cold-start
      phantom failures is `checks.sh`'s `pnpm build` rewriting `.next` under the running
      `next dev`. Proper fix is a separate `distDir` for the build; not attempted yet.
