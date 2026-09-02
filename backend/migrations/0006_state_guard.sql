-- Golden rule 4 at the database layer: collection_cases.state may only change
-- inside app.engine.state.transition(), which sets the transaction-local flag
-- app.state_transition = '1' immediately around its UPDATE and clears it after.
-- Any other UPDATE that touches state — application bug, ad-hoc SQL, wrong
-- role grant — is rejected here.
create or replace function guard_case_state_transition()
returns trigger
language plpgsql
as $$
begin
  if new.state is distinct from old.state
     and coalesce(current_setting('app.state_transition', true), '') <> '1' then
    raise exception 'collection_cases.state changes only via transition()';
  end if;
  return new;
end;
$$;

create trigger collection_cases_state_guard
before update of state on collection_cases
for each row
execute function guard_case_state_transition();
