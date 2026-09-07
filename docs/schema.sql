-- AI Cash Recovery: draft v1 schema (PostgreSQL 16+)
-- Conventions: money in integer cents, timestamps in UTC (timestamptz),
-- tenant_id on every business table, enforced by the query layer + RLS.
-- This is the pre-code draft; migrations will refine it, not redesign it.

create extension if not exists vector;      -- pgvector
-- pgai (Timescale) provides the vectorizer; see SETUP.md for install.

-- ---------------------------------------------------------------- tenancy
-- Auth is Clerk (clerk.com). A tenant IS a Clerk Organization; users and roles
-- are LOCAL MIRRORS of Clerk state (synced via Clerk webhooks + on-verify
-- provisioning) so every FK, RLS policy and audit row stays inside Postgres.
create table tenants (
  id            uuid primary key default gen_random_uuid(),
  clerk_org_id  text unique,                   -- Clerk Organization id
  name          text not null,
  settings      jsonb not null default '{}',   -- policy config, autonomy level per action
  created_at    timestamptz not null default now()
);

-- Mirrors Clerk org roles (org:staff / org:manager / org:admin, custom later);
-- rank drives require_role ordering. Synced, never authored here.
create table roles (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  clerk_role    text not null,                 -- e.g. org:staff, org:manager, org:admin
  name          text not null,                 -- staff, manager, admin, or custom
  rank          int  not null,                 -- staff=10, manager=20, admin=30
  built_in      boolean not null default true,
  unique (tenant_id, name)
);

-- Mirror of Clerk users (per org membership). Passwords, sessions and MFA live
-- in Clerk; mfa_enrolled mirrors Clerk's two-factor state for policy checks.
create table users (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  clerk_user_id text not null unique,
  email         text not null unique,
  role_id       uuid not null references roles(id),
  mfa_enrolled  boolean not null default false,
  created_at    timestamptz not null default now()
);

create table integrations (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  provider      text not null check (provider in ('qbo','gmail','nylas')),
  oauth_tokens  bytea not null,                -- encrypted at rest
  status        text not null check (status in ('connected','error','revoked')),
  last_sync_at  timestamptz,
  sync_health   jsonb not null default '{}',   -- counts, failures, staleness
  unique (tenant_id, provider)
);

-- ------------------------------------------------------- synced records
create table customers (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  qbo_id        text not null,
  name          text not null,
  terms         text,
  synced_at     timestamptz not null,
  unique (tenant_id, qbo_id)
);

create table contacts (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  customer_id   uuid not null references customers(id),
  email         text not null,
  name          text,
  is_billing    boolean not null default false,
  bounced_at    timestamptz                    -- wrong-contact blocker signal
);

create table invoices (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  customer_id   uuid not null references customers(id),
  qbo_id        text not null,
  number        text not null,
  amount_cents  bigint not null,
  balance_cents bigint not null,
  issued_date   date not null,
  due_date      date not null,
  po_reference  text,                          -- null = candidate blocker
  status        text not null,                 -- qbo status, verbatim
  synced_at     timestamptz not null,
  unique (tenant_id, qbo_id)
);

create table payments (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  customer_id   uuid references customers(id),
  qbo_id        text not null,
  amount_cents  bigint not null,
  received_date date not null,
  matched_invoice_id uuid references invoices(id),  -- null = unmatched queue
  matched_by    text check (matched_by in ('exact','human')),
  payload       jsonb not null default '{}'::jsonb,  -- QBO's raw LinkedTxn, for the matcher
  synced_at     timestamptz not null,
  unique (tenant_id, qbo_id)
);

-- Credit notes sync from QBO (CreditMemo). Creating one is HUMAN-ONLY, in QBO;
-- this table mirrors them so diagnosis and matching see the full AR picture.
create table credit_notes (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  customer_id   uuid references customers(id),
  invoice_id    uuid references invoices(id),
  qbo_id        text not null,
  amount_cents  bigint not null,
  reason        text,
  issued_date   date not null,
  synced_at     timestamptz not null,
  unique (tenant_id, qbo_id)
);

-- Contracts and POs are first-class records. Their source file lives in
-- documents (and is embedded for RAG); the structured row carries the fields
-- diagnosis and dispute comparison query directly.
create table contracts (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  customer_id   uuid not null references customers(id),
  document_id   uuid,                          -- fk added after documents (declared below)
  title         text,
  payment_terms text,
  effective_date date,
  end_date      date,
  created_at    timestamptz not null default now()
);

create table purchase_orders (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  customer_id   uuid not null references customers(id),
  invoice_id    uuid references invoices(id),
  document_id   uuid,                          -- fk added after documents (declared below)
  po_number     text not null,
  amount_cents  bigint,
  issued_date   date,
  created_at    timestamptz not null default now()
);

-- ---------------------------------------------------------- case engine
-- State moves ONLY via the transition() function; the CHECK mirrors the
-- allowed-transition table in the planning pack, section 10.
create table collection_cases (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  invoice_id    uuid not null references invoices(id) unique,
  state         text not null default 'NEW' check (state in
                ('NEW','DIAGNOSING','AWAITING_APPROVAL','CONTACTED',
                 'PROMISE_TO_PAY','BROKEN','DISPUTED','HUMAN_REVIEW','CLOSED')),
  blocker_type  text,                          -- taxonomy: missing_po, billing_error, ...
  blocker_confidence real,
  evidence      jsonb not null default '[]',   -- [{entity, id, field, note}] source refs
  break_count   int not null default 0,        -- broken promises; N => HUMAN_REVIEW
  assigned_to   uuid references users(id),
  opened_at     timestamptz not null default now(),
  closed_at     timestamptz
);

create table communications (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  case_id       uuid not null references collection_cases(id),
  direction     text not null check (direction in ('outbound','inbound')),
  gmail_message_id text,                       -- provider message id (Gmail or Nylas)
  thread_id     text,                          -- provider thread id (Nylas; Gmail uses the send's own id)
  draft_body    text,                          -- what the AI wrote
  sent_body     text,                          -- what the human sent; diff = edit signal
  classification text,                         -- PROMISE / DISPUTE / DOC_REQUEST / ...
  classification_confidence real,
  occurred_at   timestamptz not null default now()
);

-- Heuristic in v1 (method='heuristic'), ML later — same table, no migration.
create table risk_scores (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  invoice_id    uuid not null references invoices(id),
  case_id       uuid references collection_cases(id),
  score         real not null,                 -- 0..1 probability-of-problem style
  method        text not null check (method in ('heuristic','ml')),
  model_version text,
  features      jsonb not null default '{}',
  computed_at   timestamptz not null default now()
);

-- Every planned/executed collection step (cadence touches, escalations) as a
-- row: the schedule the worker executes and the history the UI shows.
create table collection_actions (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  case_id       uuid not null references collection_cases(id),
  action_type   text not null,                 -- first_email, followup, escalation, manager_flag, human_review
  communication_id uuid references communications(id),
  scheduled_for timestamptz not null,
  executed_at   timestamptz,
  status        text not null default 'scheduled' check (status in ('scheduled','executed','suspended','cancelled'))
);

-- The human-send gate as first-class rows (one per approval decision).
create table approvals (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  case_id       uuid not null references collection_cases(id),
  communication_id uuid references communications(id),
  action_type   text not null,                 -- send_email, ...
  requested_at  timestamptz not null default now(),
  decided_by    uuid references users(id),
  decided_at    timestamptz,
  decision      text check (decision in ('approved','rejected')),
  was_edited    boolean,
  reason        text                           -- reject reason (training signal)
);

create table notifications (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  user_id       uuid not null references users(id),
  kind          text not null,                 -- approval_pending, manager_flag, sync_error, ...
  payload       jsonb not null default '{}',
  created_at    timestamptz not null default now(),
  read_at       timestamptz
);

create table promises_to_pay (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  case_id       uuid not null references collection_cases(id),
  amount_cents  bigint not null,
  promised_date date not null,
  source_communication_id uuid not null references communications(id),
  status        text not null default 'open' check (status in ('open','kept','broken','superseded'))
);

create table disputes (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  case_id       uuid not null references collection_cases(id),
  reason_claimed text not null,
  flagged_at    timestamptz not null default now(),
  resolved_by   uuid references users(id),
  resolution    text,
  outcome_amount_cents bigint
);

-- ------------------------------------------------------------- RAG layer
-- Documents = the ONLY things embedded (contracts, POs, email bodies,
-- attachments). Invoices/payments are structured rows; SQL answers those.
create table documents (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  customer_id   uuid references customers(id),
  case_id       uuid references collection_cases(id),
  source        text not null check (source in ('email_body','email_attachment','upload')),
  doc_type      text,                          -- contract, po, invoice_copy, other
  filename      text,
  content       text not null,                 -- extracted text; pgai watches this column
  created_at    timestamptz not null default now()
);

-- documents is declared after contracts/purchase_orders, so their source-file
-- links attach here:
alter table contracts       add constraint contracts_document_fk       foreign key (document_id) references documents(id);
alter table purchase_orders add constraint purchase_orders_document_fk foreign key (document_id) references documents(id);

-- Chunk store written by the pgai vectorizer. Every chunk keeps its
-- document_id, so every retrieved fact cites a source record (evidence link).
create table document_chunks (
  id            bigserial primary key,
  tenant_id     uuid not null references tenants(id),
  document_id   uuid not null references documents(id) on delete cascade,
  chunk         text not null,
  embedding     vector(1536) not null,
  chunk_tsv     tsvector generated always as (to_tsvector('english', chunk)) stored
);
create index on document_chunks using hnsw (embedding vector_cosine_ops);
create index on document_chunks using gin (chunk_tsv);
create index on document_chunks (tenant_id, document_id);

-- pgai vectorizer declaration (run once; pgai owns chunk + embed + sync):
--   select ai.create_vectorizer(
--     'documents'::regclass,
--     destination => 'document_chunks',
--     embedding   => ai.embedding_openai('text-embedding-3-small', 1536),
--     chunking    => ai.chunking_recursive_character_text_splitter('content', 800, 100)
--   );
-- (Provider swappable behind the same declaration; see planning pack 7.)

-- Hybrid retrieval, ONE query, tenant scoping in the same WHERE clause:
--   with q as (select ai.embed('text-embedding-3-small', :query) as v)
--   select c.chunk, c.document_id,
--          1 - (c.embedding <=> q.v)                        as vec_score,
--          ts_rank(c.chunk_tsv, plainto_tsquery(:query))    as kw_score
--   from document_chunks c, q
--   where c.tenant_id = :tenant_id
--     and (:customer_id::uuid is null or c.document_id in
--          (select id from documents where customer_id = :customer_id))
--   order by (0.6 * (1 - (c.embedding <=> q.v))
--           + 0.4 * ts_rank(c.chunk_tsv, plainto_tsquery(:query))) desc
--   limit 12;
-- Optional rerank (Cohere/Voyage) over the top 50 when quality demands it.

-- --------------------------------------------------------- observability
create table agent_runs (
  id            uuid primary key default gen_random_uuid(),
  tenant_id     uuid not null references tenants(id),
  case_id       uuid references collection_cases(id),
  trigger       text not null,                 -- schedule, reply_webhook, human
  model         text not null,
  prompt_version text not null,
  tools_called  jsonb not null default '[]',
  tokens_in     int, tokens_out int,
  cost_estimate_cents int,
  action        text,
  confidence    real,
  human_intervened boolean not null default false,
  external_result jsonb,
  started_at    timestamptz not null default now(),
  finished_at   timestamptz
);

-- Per-tool granularity inside an agent run: which tool, what input shape,
-- what came back. agent_runs is the summary; this is the step trace.
create table agent_actions (
  id            bigserial primary key,
  tenant_id     uuid not null references tenants(id),
  agent_run_id  uuid not null references agent_runs(id),
  seq           int  not null,
  tool          text not null,                 -- get_invoice, send_email, ...
  input         jsonb not null default '{}',
  output_summary jsonb not null default '{}',
  at            timestamptz not null default now(),
  unique (agent_run_id, seq)
);

-- Append-only. Role used by the app has INSERT + SELECT only; no UPDATE,
-- no DELETE, ever. Case lifecycle must reconstruct from this + agent_runs.
create table audit_log (
  id            bigserial primary key,
  tenant_id     uuid not null references tenants(id),
  actor_type    text not null check (actor_type in ('user','agent','system')),
  actor_id      uuid,
  action        text not null,
  entity_type   text not null,
  entity_id     uuid not null,
  before        jsonb,
  after         jsonb,
  agent_run_id  uuid references agent_runs(id),
  at            timestamptz not null default now()
);

-- ------------------------------------------------------------------ RLS
-- Belt and braces on top of the central query layer:
--   alter table <t> enable row level security;
--   create policy tenant_isolation on <t>
--     using (tenant_id = current_setting('app.tenant_id')::uuid);
-- Applied to every table carrying tenant_id.
