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

**2026-09-13 — real bug found+fixed: `qbo_sync`'s delta cursor could permanently strand a
just-created row.** Surfaced when [[sandbox-grants]] re-minted the QBO OAuth grant and
`qbo-live.spec.ts` ran live for the first time in a while (it had been self-skipping with no
grant): it timed out waiting 4 minutes for a brand-new sandbox invoice to sync. Root cause — QBO's
query endpoint is eventually consistent, so a sync run right after the test's write can get an
empty result; `_run_qbo_sync` advanced `integrations.last_sync_at` unconditionally even on that
empty run, and every later `WHERE MetaData.LastUpdatedTime > cursor` delta query then permanently
excluded the row (its real timestamp was already behind the advanced cursor). Fixed by querying
with a 5-minute lookback behind the stored cursor (`QBO_SYNC_LOOKBACK`) instead of the exact value
— upserts are already idempotent (`ON CONFLICT (tenant_id, qbo_id) DO UPDATE`), so re-covering the
window on the next pass is safe and self-healing. TDD: new regression test reproduces the
empty-then-visible race directly against a mocked QBO transport. Full writeup with CI artifact
evidence: `evidence/qbo-live-root-cause.md`. PR #222, CI green including `qbo-live.spec.ts`
(21.8s, down from a 4-minute timeout).

#8 is complete — #44 and #45 both merged, parent closed. **#113 shipped** (PR #114, merged) —
found by [[l3-conversation-engine]] while building #52/#53/#25: QBO customer sync never wrote
`contacts`, so no case could pass any contact-based logic (send guard, bounce matching, reply
threading) on real synced data. Next: the matcher (#31), which consumes the `payments.payload`
linkage #45 mirrors.

**2026-09-07 — real bug found+fixed in `_invoice_values`'s PO mapping, found only by a genuine
live run.** `po_reference = row.get("PONumber")` read a field that does not exist anywhere on
QBO's real Invoice entity — confirmed by a raw API call outside the app entirely (create an
invoice with a top-level `PONumber`, it's silently dropped, never echoed back). Every invoice ever
synced from the real sandbox therefore had `po_reference` permanently NULL regardless of whatever
QuickBooks itself actually recorded — not a sandbox quirk, a code defect that would hit any real
QBO company. [[l3-conversation-engine]]'s own `evidence/issue-44-live-sync.md` had already
observed "all 31 invoices have po_reference IS NULL" and reasonably (but wrongly) attributed it to
"the sandbox company sets no PO numbers" rather than the mapping itself being broken. Real PO
numbers live in the invoice's `CustomField` array, keyed by `DefinitionId` "1"/"2"/"3" (the three
QBO "legacy" custom fields — the only ones the Accounting API round-trips at all; newer
Settings→Custom Fields entries never appear in the API response per Intuit's own docs). Fixed
`_po_reference()` to read that array; live-verified the sandbox accepts a `CustomField` write to
slot 1 via a direct API call even with the Settings-UI toggle for it switched off. Updated
`test_qbo_sync.py`/`test_reconstruction.py`'s QBO mocks to the corrected shape (16/16 green,
including a new negative case for a non-legacy `DefinitionId`); full backend suite 387
passed/4 skipped, ruff clean. See [[l3-conversation-engine]]'s Timeline for the full live-§17
run this was found during. Not yet committed.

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
2026-09-07 | live proof — [[l3-conversation-engine]] ran `qbo-sync.spec.ts` live against the
connected dev tenant: `POST /integrations/qbo/sync` triggered a real run against the actual
Intuit sandbox, completed with `last_error: null` and real `customers`/`invoices`/`payments`/
`credit_notes` counts. First time this loop's live-sandbox connection has been driven end to end
through the API (not just via a manual probe) since #45. No code changed.
2026-09-07 | fixed `_po_reference()` — full detail in Current focus. `PONumber` (a field that
never existed on a real Invoice) replaced with a read of the invoice's `CustomField` array,
matching `DefinitionId` "1"/"2"/"3" (QBO's 3 legacy custom-field slots, the only ones the
Accounting API returns for any transaction). Confirmed live: a raw create-invoice call with a
top-level `PONumber` gets it silently dropped (never echoed back); a `CustomField` write to slot 1
is accepted and echoed back correctly even though this sandbox's Settings > Sales has no custom
field toggled on — the toggle only governs the QBO web UI's own form, not API read/write. Found
while getting [[l3-conversation-engine]]'s live §17 acceptance run to actually pass — the bug
meant every real invoice's diagnosis was silently short-circuited to the deterministic "missing_po"
rule (`actor=system`) before the LLM path could ever run, on every real sandbox invoice regardless
of whether it actually carried a PO. `test_qbo_sync.py`/`test_reconstruction.py` mocks corrected to
the real `CustomField` shape; added a negative test for a non-legacy `DefinitionId` being ignored.
16/16 green, full suite 387 passed/4 skipped, ruff clean. Not yet committed.
2026-09-13 | fixed `qbo_sync`'s delta-cursor eventual-consistency bug — full detail in Current
focus. Added `QBO_SYNC_LOOKBACK = timedelta(minutes=5)`; the delta query now asks QBO for
`LastUpdatedTime > (last_sync_at - lookback)` while the stored cursor itself stays uncapped.
Dispatched via `/orchestration` (Codex): one worker investigated and wrote
`evidence/qbo-live-root-cause.md`, a second implemented the fix TDD-first
(`test_qbo_sync_overlap_recovers_row_hidden_on_first_delta_run`, fails pre-fix/passes post-fix).
Verified independently before opening the PR: `pytest tests/test_qbo_sync.py -q` → 19 passed;
worker additionally reported the full suite (427 passed/4 skipped) and ruff/lint-invariants clean.
PR #222, CI green including the live `qbo-live.spec.ts` (21.8s) and `qbo-sync.spec.ts` (7.8s).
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
