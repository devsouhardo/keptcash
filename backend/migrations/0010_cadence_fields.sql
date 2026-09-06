-- Collection cadence state (#28). Manager notification delivery remains out
-- of scope; this timestamp is the durable manager-attention signal.
alter table collection_cases add column flagged_manager_at timestamptz;

-- A classified reply/promise/dispute suspends pending cadence work as soon as
-- transition() moves the case out of CONTACTED. RETRY is intentionally not in
-- this list: cadence email diagnosis temporarily enters DIAGNOSING and must
-- retain its later scheduled boundaries until the human-send gate completes.
create or replace function suspend_cadence_actions_on_contact_exit()
returns trigger
language plpgsql
as $$
begin
  if old.state = 'CONTACTED'
     and new.state in ('PROMISE_TO_PAY', 'DISPUTED') then
    update collection_actions
    set status = 'suspended'
    where tenant_id = new.tenant_id
      and case_id = new.id
      and status = 'scheduled';
  end if;
  return new;
end;
$$;

create trigger collection_cases_cadence_suspend
after update of state on collection_cases
for each row
execute function suspend_cadence_actions_on_contact_exit();
