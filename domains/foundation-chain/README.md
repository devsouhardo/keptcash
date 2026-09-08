---
kind: domain
domain: foundation-chain
status: active
goal: Ship ai-cash-recovery's backend foundation issues (#1 migrations, #2 tenancy/RLS, #42/#43 Clerk auth, #5 audit log, #7 worker/queue, #6 QBO OAuth) in dependency order via Orca-orchestrated Codex workers, so downstream integration work (starting with #8/#44 QBO sync) is unblocked.
cadence: manual
---

# foundation-chain — clear the backend dependency graph so real feature issues can start

Consumes: GitHub issues in `ledgercross-team/ai-cash-recovery` (issue body is the spec, fetched
fresh via `gh issue view <n>` before each dispatch). Produces: one merged PR per issue, landed in
dependency order, plus a Timeline entry here per issue shipped. Runs via Orca `/orchestration`
(`orca orchestration worker-start --agent codex`), one worker at a time since each issue's code
must exist on `main` before the next one branches.

## Current focus
Chain complete. The 7-issue foundation (PRs #68-#74) and #44 (PR #75, merged 4a7ad98) are all on
`main`. #8's remaining slice (#45) is owned by [[qbo-sync]] from here. This loop is idle unless a
new backend-foundation issue appears.

## Backlog
- [x] #44 — QBO sync customers + invoices — **done**, PR #75 merged (4a7ad98), proven
      against the real Intuit sandbox.
- [ ] #45 — **handed off to [[qbo-sync]]**; that loop now owns the QBO pipeline.
- [x] Dokploy deploy of `keptcash.tuiber.com` — PR #147 + Doppler `prd` via Dokploy's vault
      provider; live on production Clerk (#149/#150), same-origin `/api` (#151). `docs/DEPLOY.md`.
- [x] crabbox + Daytona per-agent boxes — scaffold PR #146; fixes + live proof PR #148. Snapshot `keptcash-test` built; fresh box → `STACK READY` →
      e2e 29 passed / 6 skipped / 0 failed → released. See `docs/TESTING.md` "Cloud boxes".

## Evidence & analysis
[[ci-uv-cache-prune-flake]] — recurring CI flake pattern found while running this chain (not a
code defect; rerun fixes it, always verify raw logs first).

## Metrics
`metrics/` — not wired up yet. Would track: issues landed per run, time-to-merge, CI pass rate on
first worker attempt. Loose numbers from this run: 7/7 issues landed, 5/7 CI green on first try,
2/7 needed a rerun (both the known uv-cache-prune flake, not real failures), every merged PR
needed at least one coordinator-side fix-forward for a stale test assertion the previous issue's
worker couldn't touch (file-scope boundaries are strict per-issue, so cross-issue test debt
routinely lands on the coordinator — expected, not a bug in the process).

## Timeline
2026-09-01 | test run — dispatched a Claude Sonnet/high worker via `orca orchestration
worker-start` for issue #1. Worker did real TDD work (installed colima+docker since neither was
present), opened real PR #68, and an independent verifier sub-agent confirmed the migrator works
against a real Postgres. Orca's own `worker_done`/heartbeats were rejected mid-task
(`identity_changed` on the dispatch pane), so the task was settled and marked complete manually
after independently verifying the PR via `gh pr view`. PR #68's `e2e` CI check failed (the
uv-cache-prune flake, see [[ci-uv-cache-prune-flake]]) — user paused before merge to look into it;
rerun came back green and it merged.

2026-09-01 | full chain — switched to `--agent codex` workers per user instruction for #2 onward.
Landed #2 (tenant scoping + RLS, PR #69: also fixed test_migrate.py's now-stale exact-match
migration-list assertions), #42 (Clerk JWT verification + mirrors, PR #70: reviewed the token
verification code directly — org_id/tenant_id only ever resolved server-side, JWKS TTL-cached,
never trusts client-supplied org/role), #43 (RBAC + webhook sync + dev seed, PR #71: allowed the
worker to touch main.py for router registration and uv.lock as mechanical byproducts despite the
issue's stated file list omitting them; fixed 3 more stale `delete from audit_log` test-teardown
statements post-#5's append-only trigger, wired seed_dev.py into the audit helper), #5 (append-only
audit log, PR #72: independently confirmed the UPDATE/DELETE-raises trigger and the critical
cross-tenant-adjacent tests against a real Postgres, not just CI, since CI's `backend` job has no
Postgres service and DB-dependent tests silently skip there), #7 (worker + Postgres job queue, PR
#73: verified `FOR UPDATE SKIP LOCKED` claim logic and RLS-forced `jobs` table directly, bumped
`BASELINE_TABLE_COUNT` 24→25 post-merge), and #6 (QBO OAuth + encrypted token store, PR #74: all
31 backend tests green with no scope conflicts this time; the one gap — the issue's manual live
Intuit-sandbox OAuth dance — genuinely couldn't be done in this environment, no Doppler/`.env`,
and the worker documented that honestly instead of faking it). Every PR was verified against a
real migrated Postgres by the coordinator (not just CI, and not just the worker's self-report)
before merging, and every commit/PR body was checked clean of AI-attribution footers. Issue #44
is now unblocked.

2026-09-01 | issue #44 — dispatched a Codex worker (run_c948a4682ea8, task_cd4c9ae41a38) for
`qbo_sync.py` (customers + invoices upsert, exact-Decimal-cents, unseen-customer resolution,
5-min recurring registration, 429 backoff via #7's retry machinery). Worker hit the same gap #6
did — no Doppler/`.env`/QBO sandbox credentials in this environment — asked whether creds were
available; told to prove everything reachable locally and open the PR honestly documenting the
live-sandbox gap rather than fake it. Opened draft PR #75 (branch `feat/8a-sync-core`, not
merged). Coordinator independently verified in a scratch worktree against the worker's own live
`ai-cash-recovery-db-1` Postgres container on :5433: 7/7 new `test_qbo_sync.py` tests green, all
38 backend tests green (no cross-issue scope conflicts this time), ruff clean, no `float(` in the
diff, every tenant-scoped query correctly filtered, `on conflict (tenant_id, qbo_id)` upserts
correct. PR body and commit message both clean of AI-attribution footers. Left unmerged pending
a merge decision; #45 stays queued until #44 lands on main.
2026-09-08 | crabbox-setup (Daytona flavour) scaffolded: devbox/Dockerfile, .crabbox.yaml, setup.sh,
cbx.sh, .playwright/cli.config.json. setup.sh proven locally against the running dev stack (STACK
READY in 8s, migrate + seed idempotent). crabbox 0.52.0 + daytona CLI 0.210.0 installed on the Mac
mini; no Daytona credential exists anywhere (Doppler checked), so snapshot build + first lease wait
on `daytona login`.
2026-09-08 | crabbox live proof: first box exposed two real bugs (cbx.sh sourced the empty .env template
over Doppler secrets; snapshot lacked psql for e2e/helpers/db.ts). Both fixed, snapshot rebuilt, full
cycle green on a fresh box (29/29 runnable specs). Daytona auth: API key in Doppler dev + ~/.config/crabbox/env.
2026-09-09 | e2e overhaul: 26 spec files / ~95 tests, seeded per flow, all roles, worker-driven engine
specs, live service specs, services + deploy gates, 5xx/pageerror fixture; invariant lints in checks.sh
+ CI; verify skill refreshed; setup.sh runs connect-sandbox on boxes. See LOG.md 2026-09-09.
