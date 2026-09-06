---
name: contacts-table-never-populated
description: >-
  RESOLVED (2026-09-06, #113/PR #114): QBO customer sync never wrote to `contacts`, so no case
  could pass any contact-based logic on real synced data.
metadata:
  type: signal
  domain: [l3-conversation-engine, qbo-sync]
  status: resolved
---

**Resolved** by [[qbo-sync]]'s #113 (PR #114, `dd88c5c`): `qbo_sync.py`'s new `_upsert_contact`
writes a `contacts` row from QBO's `Customer.PrimaryEmailAddr` on every customer sync, with a
unique constraint (migration `0009_contact_unique.sql`) so resync doesn't duplicate rows and
never clears a real `bounced_at` set by [[l3-conversation-engine]]'s #53. Live-proven against the
real dev-local Postgres. Original write-up below for context.

Found while implementing #52 (Gmail send handler). `backend/app/connectors/gmail_send.py`
refuses to send to anyone who isn't a synced `contacts.is_billing` row for the customer — a
deliberate hard guard (planning pack, golden rule 7 adjacent: never send anywhere the product
didn't itself sync). But nothing ever inserts into `contacts`:

- `qbo_sync.py`'s `_upsert_customer` / `_customer_values` (backend/app/connectors/qbo_sync.py:131,187)
  only touches `customers` — no `PrimaryEmailAddr` mapping.
- `grep -rn "insert into contacts" backend/app/` returns nothing.

Effect: **no case can ever pass the send hard-guard on real data**, independent of the
missing-Gmail-credentials gap already known ([[l2-case-engine]], [[qbo-sync]]). Even with valid
sandbox tokens, there is no synced contact to send to — only a hand-seeded row would work, which
is what #52's e2e spec had to fall back to (`E2E_GMAIL_CASE_ID` naming a manually seeded case).

This also blocks #53 (bounce detection reads `contacts.bounced_at`) and #25/#26's reply-threading
path from ever being proven against real synced data, not just against fixtures.

**Fix shape (not yet scoped as an issue):** QBO's `Customer.PrimaryEmailAddr` (and likely
`BillEmail` on the invoice) needs a mapping into `contacts` during sync, with `is_billing = true`
for the primary. Belongs in [[qbo-sync]] since it's a sync-pipeline gap, not a conversation-engine
one — [[l3-conversation-engine]] just discovered it.
