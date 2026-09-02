---
kind: domain
domain: qbo-sync
status: active
goal: Own the QuickBooks Online data pipeline end to end — customers, invoices, payments and credit notes landing correctly in Postgres, with sync health observable and every claim proven against the real Intuit sandbox rather than mocks.
cadence: manual
---

# qbo-sync — the QBO data pipeline, proven against a live sandbox

Consumes: GitHub issues under #8 (issue body is the spec, fetched fresh via `gh issue view <n>`),
and the **live Intuit sandbox company** connected to the local stack. Produces: one merged PR per
issue plus live evidence in `evidence/`, and a Timeline entry per run here.

Split off from [[foundation-chain]], whose charter was the backend foundation (#1-#7, done). That
loop's #45 backlog line is handed off here. This loop exists because the QBO surface has a cadence
the rest of the backend does not: **its bugs are only reachable through real API calls.**

## Current focus
#45 — payments + credit-memo sync, `sync_health`, and the manual trigger route (`POST
/integrations/qbo/sync`). #44 landed (PR #75, commit 4a7ad98); the sandbox is connected and
syncing.

## Backlog
- [ ] #45 — Payments + CreditMemos delta sync (upsert by `(tenant_id, qbo_id)`, mirror only);
      carry QBO's payment→invoice linkage into the payload jsonb for #31 but do NOT match here;
      write `sync_health` (per-entity counts, last error, staleness) after every run; add
      `POST /integrations/qbo/sync` (manager+); `e2e/tests/qbo-sync.spec.ts` behind
      `requireSandbox()` with a loud skip when creds are absent. Branch `feat/8b-sync-payments`.
      Ships via `/verify` (proof + PR).
- [ ] Wire `APP_ENCRYPTION_KEY` into GitHub Actions secrets — CI cannot exercise any QBO path
      without it, so every QBO test is local-only today.
- [ ] Revisit the `Accept: application/json` class of bug — audit remaining connectors for
      request headers the mock transport does not assert.

## Evidence & analysis
`evidence/issue-44-live-sync.md` — the live #44 run, the XML/`Accept` bug, and its fix.

## Metrics
`metrics/` — TBD. Candidate: per-run entity counts straight out of `integrations.sync_health`
once #45 writes it.

## Timeline
2026-09-02 | test run — probed the live sandbox for #45's entities (Payment, CreditMemo) using
the stored OAuth token. The probe never reached Intuit: the connected `integrations` row and all
29/31 synced rows from #44 were **gone**. Root-caused to `backend/tests/test_migrate.py`, whose
`autouse` fixture runs `drop schema public cascade` on the shared dev `DATABASE_URL` — so
`uv run pytest` wipes the dev database, seeded users, synced data and the encrypted QBO tokens.
Filed [[pytest-drops-dev-database]]. Reconnecting needs a human Intuit consent, so #45's live
probe is deferred until then; nothing about #45's code scope changed.
