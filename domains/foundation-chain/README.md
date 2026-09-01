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
The full chain is done: #1 → #2 → #42 → #43 → #5 → #7 → #6 all merged to main
(PRs #68, #69, #70, #71, #72, #73, #74). Issue #44 (QBO sync — customers + invoices) is now
unblocked and is the natural next backlog item, but nothing has been dispatched for it yet.

## Backlog
- [ ] #44 — QBO sync: customers + invoices (part 1 of #8) — now unblocked, not started
- [ ] #45 — QBO payments sync + sync-health + manual trigger (part 2 of #8) — depends on #44
- [ ] Consider wiring `qbo_sync` into the worker's `RECURRING` registry once #44 lands (issue #7
      shipped the registry empty, by design — #44/#8 is meant to register into it)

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
