-- Approval gate (#21): why a human rejected a draft (training signal), and the
-- idempotency key that lets a replayed approve/reject return its original
-- result instead of acting twice.
alter table communications add column reject_reason text;
alter table approvals add column idempotency_key text;
create unique index approvals_idempotency_idx
  on approvals (tenant_id, idempotency_key)
  where idempotency_key is not null;
