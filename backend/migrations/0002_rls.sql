-- Enforce tenant isolation in the database as a second line of defence behind
-- the application tenancy connection helper. The table owner is subject to
-- these policies too; only an administrator connection can bypass RLS.

-- The local development database runs its `app` login as a superuser so the
-- migrator can bootstrap the schema. Give tenant connections a non-bypass role
-- in that case; production app roles are already non-superusers and do not
-- need this compatibility role.
do $$
declare
  table_name text;
  tenant_tables constant text[] := array[
    'roles', 'users', 'integrations', 'customers', 'contacts', 'invoices',
    'payments', 'credit_notes', 'contracts', 'purchase_orders',
    'collection_cases', 'communications', 'risk_scores', 'collection_actions',
    'approvals', 'notifications', 'promises_to_pay', 'disputes', 'documents',
    'document_chunks', 'agent_runs', 'agent_actions'
  ];
begin
  if exists (
    select 1 from pg_roles where rolname = current_user and rolsuper
  ) then
    if not exists (select 1 from pg_roles where rolname = 'keptcash_tenant') then
      create role keptcash_tenant nologin;
    end if;
    execute format('grant keptcash_tenant to %I', current_user);
    execute 'grant usage on schema public to keptcash_tenant';
    execute 'grant select on table tenants to keptcash_tenant';
    foreach table_name in array tenant_tables loop
      execute format(
        'grant select, insert, update, delete on table %I to keptcash_tenant',
        table_name
      );
    end loop;
    execute 'grant select, insert on table audit_log to keptcash_tenant';
    execute 'grant usage, select on all sequences in schema public to keptcash_tenant';
  end if;
end
$$;

alter table roles enable row level security;
alter table roles force row level security;
create policy tenant_isolation on roles
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table users enable row level security;
alter table users force row level security;
create policy tenant_isolation on users
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table integrations enable row level security;
alter table integrations force row level security;
create policy tenant_isolation on integrations
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table customers enable row level security;
alter table customers force row level security;
create policy tenant_isolation on customers
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table contacts enable row level security;
alter table contacts force row level security;
create policy tenant_isolation on contacts
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table invoices enable row level security;
alter table invoices force row level security;
create policy tenant_isolation on invoices
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table payments enable row level security;
alter table payments force row level security;
create policy tenant_isolation on payments
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table credit_notes enable row level security;
alter table credit_notes force row level security;
create policy tenant_isolation on credit_notes
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table contracts enable row level security;
alter table contracts force row level security;
create policy tenant_isolation on contracts
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table purchase_orders enable row level security;
alter table purchase_orders force row level security;
create policy tenant_isolation on purchase_orders
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table collection_cases enable row level security;
alter table collection_cases force row level security;
create policy tenant_isolation on collection_cases
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table communications enable row level security;
alter table communications force row level security;
create policy tenant_isolation on communications
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table risk_scores enable row level security;
alter table risk_scores force row level security;
create policy tenant_isolation on risk_scores
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table collection_actions enable row level security;
alter table collection_actions force row level security;
create policy tenant_isolation on collection_actions
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table approvals enable row level security;
alter table approvals force row level security;
create policy tenant_isolation on approvals
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table notifications enable row level security;
alter table notifications force row level security;
create policy tenant_isolation on notifications
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table promises_to_pay enable row level security;
alter table promises_to_pay force row level security;
create policy tenant_isolation on promises_to_pay
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table disputes enable row level security;
alter table disputes force row level security;
create policy tenant_isolation on disputes
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table documents enable row level security;
alter table documents force row level security;
create policy tenant_isolation on documents
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table document_chunks enable row level security;
alter table document_chunks force row level security;
create policy tenant_isolation on document_chunks
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table agent_runs enable row level security;
alter table agent_runs force row level security;
create policy tenant_isolation on agent_runs
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table agent_actions enable row level security;
alter table agent_actions force row level security;
create policy tenant_isolation on agent_actions
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);

alter table audit_log enable row level security;
alter table audit_log force row level security;
create policy tenant_isolation on audit_log
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);
