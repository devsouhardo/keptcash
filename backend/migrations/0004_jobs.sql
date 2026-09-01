-- Postgres is the queue: there is no broker to operate or keep in sync.
create table jobs (
  id          uuid primary key default gen_random_uuid(),
  tenant_id   uuid not null references tenants(id),
  kind        text not null,
  payload     jsonb not null default '{}',
  run_at      timestamptz not null default now(),
  claimed_at  timestamptz,
  finished_at timestamptz,
  attempts    int not null default 0 check (attempts >= 0),
  last_error  text,
  status      text not null default 'queued'
              check (status in ('queued', 'running', 'done', 'failed'))
);

create index jobs_claim_idx on jobs (tenant_id, status, run_at, id);

-- Tenant connections are deliberately granted only the queue operations they
-- need; the worker still enters through tenant_connection for every tenant.
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'keptcash_tenant') then
    grant select, insert, update, delete on table jobs to keptcash_tenant;
  end if;
end
$$;

alter table jobs enable row level security;
alter table jobs force row level security;
create policy tenant_isolation on jobs
  using (tenant_id = current_setting('app.tenant_id')::uuid)
  with check (tenant_id = current_setting('app.tenant_id')::uuid);
