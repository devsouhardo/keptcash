-- QBO links a Payment to the invoices it settles (Payment.Line[].LinkedTxn[]).
-- The matcher (#31) needs that linkage, but the sync must not act on it, so we
-- mirror QBO's raw linkage alongside the payment and leave matched_invoice_id
-- to the matcher. Neither the baseline schema nor docs/schema.sql had anywhere
-- to put it.
alter table payments add column if not exists payload jsonb not null default '{}'::jsonb;
