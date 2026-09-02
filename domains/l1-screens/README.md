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
Wave 1 complete — PRs #88 (#12), #90 (#14), #89 (#46) all open and green on all four checks,
awaiting the merge decision. Wave 2 (**#13**, **#47**) is dispatch-ready but blocked on those
merges: #13 needs `frontend/lib/money.ts` on `main`, #47 needs #46's 403 contract.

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
- [ ] #13 — invoices list + detail. **Blocked on #12** for `frontend/lib/money.ts`; its own file
      list does not include that util and the issue forbids a second conversion site.
      Branch `feat/13-invoices-ui`.
- [ ] #47 — Clerk MFA surfaces + e2e TOTP helper. **Blocked by #46.** Branch `feat/47-mfa-ui`.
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
