-- The audit log is an immutable history.  Enforce this in the database so the
-- invariant holds even when an application path or role grant is wrong.
create or replace function prevent_audit_log_mutation()
returns trigger
language plpgsql
as $$
begin
  raise exception 'audit_log is append-only';
end;
$$;

create trigger audit_log_append_only
before update or delete on audit_log
for each row
execute function prevent_audit_log_mutation();
