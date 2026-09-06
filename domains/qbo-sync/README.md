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
#8 is complete — #44 and #45 both merged, parent closed. **#113 shipped** (PR #114, merged) —
found by [[l3-conversation-engine]] while building #52/#53/#25: QBO customer sync never wrote
`contacts`, so no case could pass any contact-based logic (send guard, bounce matching, reply
threading) on real synced data. Next: the matcher (#31), which consumes the `payments.payload`
linkage #45 mirrors.

## Backlog
- [x] #113 — **PR #114**, merged (`dd88c5c`). Syncs QBO `Customer.PrimaryEmailAddr` into
      `contacts` (`is_billing = true`) via `_upsert_contact`, unique constraint (migration
      `0009_contact_unique.sql`) so resync doesn't duplicate rows, never clears a real
      `bounced_at` set by [[l3-conversation-engine]]'s #53. See [[contacts-table-never-populated]].
- [x] #45 — **done**, PR #79 merged (2d46ad8): 16 payments + 1 credit note landed live, 0 matched,
      all 16 carrying `LinkedTxn`. Original scope below.
- [ ] ~~#45~~ — Payments + CreditMemos delta sync (upsert by `(tenant_id, qbo_id)`, mirror only);
      carry QBO's payment→invoice linkage into the payload jsonb for #31 but do NOT match here;
      write `sync_health` (per-entity counts, last error, staleness) after every run; add
      `POST /integrations/qbo/sync` (manager+); `e2e/tests/qbo-sync.spec.ts` behind
      `requireSandbox()` with a loud skip when creds are absent. Branch `feat/8b-sync-payments`.
      Ships via `/verify` (proof + PR).
- [x] Wire `APP_ENCRYPTION_KEY` into GitHub Actions secrets — **done**, PR #80 (3bf9a15); a
      freshly generated key, not the local dev one.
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
2026-09-02 | #45 shipped — fixed the dev-db wipe first ([[pytest-drops-dev-database]], PR #78
merged) so the live evidence could survive, then built payments + credit memos, `sync_health`, and
`POST /integrations/qbo/sync` TDD-first (47 backend tests). Live sandbox: 29 customers / 31
invoices / 16 payments / 1 credit note, idempotent across two runs, 0 matched, 16/16 carrying
QBO's `LinkedTxn` for #31. Two out-of-list changes flagged in PR #79: migration 0005 adding
`payments.payload` (absent from the baseline **and** `docs/schema.sql` — the spec of record has
the gap), and `requireQboSandbox()` splitting the Gmail requirement out of the QBO guard.
2026-09-02 | #45 merged (PR #79, commit 2d46ad8); #8's parent closed with both sub-issues done.
Loop's next target is #31 (payment matching), the consumer of `payments.payload`.
2026-09-02 | closed the three loose ends from #8 (PR #80, 3bf9a15): added a fast `e2e-typecheck`
CI job so an e2e type error fails a PR — `ci.yml` never typechecked `e2e/` and `mac.yml` only runs
on push-to-main, which is how #77 landed red; wired `APP_ENCRYPTION_KEY` into Actions as a fresh
key; and reconciled `docs/schema.sql` with migration 0005's `payments.payload`. Gate proven by
injecting a deliberate TS2322 and watching it fail.
2026-09-06 | #113 shipped — `_upsert_contact` reads QBO's `Customer.PrimaryEmailAddr`, writes a
`contacts` row (`is_billing = true`) on an `ON CONFLICT (tenant_id, customer_id, email) DO UPDATE`
that only ever refreshes `name` — `bounced_at` stays untouched across resync (proven directly: a
fixture bounce set by #53's logic survives a second sync in the same test). No email on the QBO
row → no row written, no placeholder invented. Migration `0009_contact_unique.sql` (re-verified
as the real next number — `0008` had landed in [[l3-conversation-engine]]'s #53 since this issue
was filed). 3 new tests, full suite 229 passed/1 skipped, ruff clean, live round-trip against the
real dev-local Postgres (`evidence/issue-113-contacts-sync-roundtrip.txt`) — no live Intuit
sandbox reconnection needed, matching the issue's acceptance criteria. Dispatched via
`/orchestration` (Claude Sonnet, high effort), independently reran by the coordinator before
merging. PR #114 (`dd88c5c`), CI green. Closes the gap [[contacts-table-never-populated]] filed.
