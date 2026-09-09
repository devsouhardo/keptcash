# Dev setup: prerequisites and credentials

Everything a developer needs in hand before writing code. Gathering the
external credentials is the long pole; start these on day one.

## Toolchain (mac + linux)

| Tool | mac | linux |
|---|---|---|
| docker | Docker Desktop or OrbStack | `pacman -S docker` / `apt install docker.io` |
| tmux | `brew install tmux` | package manager |
| uv | `brew install uv` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| pnpm | `brew install pnpm` | `corepack enable pnpm` |
| psql | `brew install libpq` (keg-only — put `/opt/homebrew/opt/libpq/bin` on PATH) | `pacman -S postgresql-libs` / `apt install postgresql-client` |

First, on any new machine: `scripts/dev-local.sh doctor` — verifies every tool,
version, and the Docker architecture, with a fix hint per miss.

Then: `scripts/dev-local.sh install` (installs backend, frontend, e2e deps and
the Playwright chromium build — native on Apple silicon), `cp .env.example .env`,
fill credentials, `scripts/dev-local.sh up`. Postgres runs in Docker on host
port **5433** (avoids clashing with a locally installed Postgres); `up` applies
`backend/migrations/*.sql` in order via `backend/app/migrate.py` (source of
truth for the schema — `docs/schema.sql` is the human-readable reference).
`db-reset` destroys the volume; the next `up` re-applies every migration.

## Accounts and credentials

## Secrets: Doppler is the source of truth

Secrets live in **Doppler**, project **`keptcash`** (workplace `ledgercross-team`),
configs `dev` / `stg` / `prd`. Once per machine:

```
brew install dopplerhq/cli/doppler   # linux: see docs.doppler.com/docs/install-cli
doppler login
doppler setup --no-interactive       # reads doppler.yaml → keptcash/dev
```

`scripts/dev-local.sh` and `scripts/checks.sh` detect the setup and run every
server/test through `doppler run` automatically. No doppler on a machine? A
local `.env` (from `.env.example`) still works as the fallback — but team
credential changes happen in Doppler, not in chat messages. CI reads the same
values: Doppler's GitHub integration syncs every secret in `dev` into the
repo's Actions secrets (Doppler → Integrations → GitHub, sync "Actions:
ledgercross-team / ai-cash-recovery"). Never set a secret by hand in GitHub;
add it to `dev` and the sync overwrites GitHub within seconds.

| What | Where | Notes |
|---|---|---|
| Doppler | dashboard.doppler.com | Project `keptcash`. All keys below get their values here (`dev` config). Free Developer plan covers the team pilot. |
| Clerk application | clerk.com | Auth (login UI, sessions, TOTP MFA) + **Organizations = tenants**. Create a dev instance; enable Organizations; dev instance: define org roles `org:staff`, `org:manager`, `org:admin` (free there); enable TOTP 2FA. Keys: publishable + secret; add a webhook endpoint (user/org/membership events, svix secret). **Production instance: keep Clerk's built-in roles only** (`org:admin`, `org:member`). Custom roles there need the $100/mo B2B add-on, so the backend maps `org:member` to our staff rank (`normalize_clerk_role` in `backend/app/auth.py`) and production has no manager tier: admins do everything manager+ gates. MFA needs Pro. In **both** the dev and prod Clerk instances, flip on User & Authentication → Multi-factor → "Require two-step verification" so Clerk itself mandates enrollment; the backend's `require_mfa` grace window (`backend/app/auth.py`) is belt-and-braces on top of that, not a substitute for it. |
| QuickBooks developer app | developer.intuit.com | OAuth2 client id + secret. Create a **sandbox company** and seed it with test customers/invoices/payments. Production keys require Intuit app review; start it early. |
| Google Cloud project | console.cloud.google.com | Enable Gmail API. OAuth consent screen + client id/secret with scopes `gmail.readonly`, `gmail.send`, `gmail.modify`. A dedicated test Google account plays the tenant mailbox. These are **restricted scopes**: dev/test works unverified (test users), but production requires Google OAuth verification + an annual CASA security assessment — weeks of lead time, start before the pilot. |
| LLM provider | Gemini on Vertex AI (GCP project `keptcash`) | Behind `backend/app/ai/llm.py`; `LLM_MODEL_<TASK>` picks the model per task. Vertex AI API is enabled on `keptcash`. Local auth: `gcloud auth application-default login` (ADC). Servers: the org policy `iam.disableServiceAccountKeyCreation` is enforced, so there are **no JSON keys** — attach the service account `keptcash-llm@keptcash.iam.gserviceaccount.com` (roles/aiplatform.user) to the runtime, or use Workload Identity Federation; `GOOGLE_SERVICE_ACCOUNT_JSON` only works if that policy is ever relaxed. `GEMINI_API_KEY` (a Google Cloud API key restricted to the Generative Language API, or an AI Studio key) routes the same calls to the Gemini API instead; on the VPS it is the only option. Doppler holds `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`, `LLM_MODEL_*`. |
| Embeddings | Gemini (`GEMINI_API_KEY`, same key as the LLM) | The pgai vectorizer worker embeds `documents` with `gemini-embedding-001` at 1536 dims (`backend/migrations/0014_gemini_embeddings.sql`, via pgai's litellm implementation), and `backend/app/ai/retrieve.py` embeds queries with the same model. No OpenAI anywhere. Without the key the stack runs; documents just never get chunks. |
| Rerank key (later) | Cohere or Voyage | Not needed for v1 start; the hybrid query ships without it. |

## Local stack

- Python 3.12+, uv (backend)
- Node 20+, pnpm (frontend)
- PostgreSQL 16 + `pgvector` (`pgvector/pgvector:pg16`, multi-arch: native on
  Apple silicon and x86). pgai's `ai` schema is **vendored into
  `backend/migrations/0012_pgai.sql`** (the SQL `pgai install` 0.12.1 runs), so
  no pgai-flavoured image, no plpython: the migrator alone makes any database
  — dev, test, CI — vectorizer-ready. The declaration lives in the same file.
- `timescale/pgai-vectorizer-worker:v0.12.1` (compose service `vectorizer`,
  also multi-arch), pinned to the vendored pgai version. It polls the queue
  pgai's trigger fills on `documents` insert/update and writes
  `document_chunks`. `scripts/dev-local.sh up` starts it with the db; the
  `GEMINI_API_KEY` reaches it through `doppler run -- docker compose up -d`
  (which `up` does) or `.env`.

## Environment variables (planned)

```
DATABASE_URL=
NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY=   CLERK_SECRET_KEY=   CLERK_WEBHOOK_SECRET=
QBO_CLIENT_ID=            QBO_CLIENT_SECRET=        QBO_ENVIRONMENT=sandbox
QBO_REDIRECT_URI=http://localhost:8000/integrations/qbo/callback
ALLOW_PRODUCTION_QBO=0    # production remains blocked unless explicitly set to 1
GOOGLE_CLIENT_ID=         GOOGLE_CLIENT_SECRET=
GMAIL_REDIRECT_URI=http://localhost:8000/integrations/gmail/callback
NYLAS_API_KEY=              # Nylas mail provider (#140): tenant Gmail/Outlook via Nylas hosted OAuth, or Nylas-hosted Agent Accounts
NYLAS_CLIENT_ID=
NYLAS_API_URI=https://api.us.nylas.com   # api.eu.nylas.com for EU applications
NYLAS_REDIRECT_URI=http://localhost:8000/integrations/nylas/callback
NYLAS_WEBHOOK_SECRET=       # from the webhook you register for POST /webhooks/nylas (message.created)
NYLAS_AGENT_DOMAIN=         # a domain registered in the Nylas dashboard, e.g. keptcash.nylas.email
GOOGLE_CLOUD_PROJECT=     GOOGLE_CLOUD_LOCATION=    GOOGLE_SERVICE_ACCOUNT_JSON=   LLM_MODEL_DIAGNOSIS= LLM_MODEL_CLASSIFY= LLM_MODEL_DRAFT= LLM_MODEL_EXTRACT=
APP_ENCRYPTION_KEY=       # OAuth token encryption at rest
MFA_GRACE_DAYS=7          # days a user may sign in without MFA before 403 mfa_required (tenant setting overrides)
```

Register the exact value of `QBO_REDIRECT_URI` in the Intuit developer app's
OAuth redirect URI allow-list. Keep it on the API origin (not the frontend);
the local default is `http://localhost:8000/integrations/qbo/callback`.

### Google / Gmail consent screen

The Gmail connector (`POST /integrations/gmail/connect`) needs a Google Cloud
OAuth client before the dance will complete:

1. **Google Cloud console → APIs & Services → Library → enable the Gmail API**
   for the project.
2. **OAuth consent screen** — User type *External*, publishing status
   *Testing*. Add the dedicated test mailbox (`E2E_GMAIL_TEST_ADDRESS`) under
   **Test users**; in Testing mode only listed accounts may consent.

   *Internal* is only selectable when the Cloud project belongs to a Google
   Workspace / Cloud Identity organisation; on a consumer account it is greyed
   out, so External is the only option.
3. Add exactly these three scopes, and no others:
   - `https://www.googleapis.com/auth/gmail.readonly`
   - `https://www.googleapis.com/auth/gmail.send`
   - `https://www.googleapis.com/auth/gmail.modify`

   They are restricted scopes. Testing mode does not require Google
   verification; publishing to Production later does (a security assessment).
4. **Credentials → Create credentials → OAuth client ID → Web application.**
   Under *Authorized redirect URIs* add the exact value of `GMAIL_REDIRECT_URI`
   (local default `http://localhost:8000/integrations/gmail/callback`) — it must
   match character for character, and it lives on the API origin, not the
   frontend. Copy the client ID and secret into `GOOGLE_CLIENT_ID` /
   `GOOGLE_CLIENT_SECRET`.

   Leave *Authorized JavaScript origins* empty: it is only used by browser-side
   flows, and this is a server-side authorization-code exchange. `http://` is
   accepted here only because the host is `localhost`.

**Testing mode expires refresh tokens after 7 days.** A connected mailbox will
stop refreshing about weekly and needs a fresh human consent — budget for that
in dev and e2e rather than treating it as a bug. Escaping the 7-day clock means
publishing to *Production*, which for these three restricted scopes requires
Google verification plus a third-party security assessment.

The connector requests `access_type=offline` with `prompt=consent`, because
Google only returns a refresh token on a fresh consent. Approve **every**
permission on the consent screen: a partial grant is stored as
`status = 'error'` naming the missing scope, not as a working connection.

Never connect a mailbox other than the designated test address (`docs/TESTING.md`).

Secrets live in a secrets manager in deployed environments; `.env` is
local-only and git-ignored.

## Definition of "environment ready"

1. Migrations applied (vectorizer included); inserting a row into
   `documents` produces rows in `document_chunks` automatically
   (`backend/tests/test_vectorizer.py` proves it; needs `GEMINI_API_KEY`).
2. QBO sandbox OAuth completes and a sync pulls its invoices into `invoices`.
3. Gmail OAuth completes; the app can send an email from the test mailbox
   and read the reply thread.
4. The hybrid retrieval query in `schema.sql` returns chunks for a seeded
   contract PDF, scoped to the right tenant.

When all four pass, week 1 of the roadmap starts for real.

## Where things run

Deployment topology (VPS, Cloudflare, SaaS APIs) is in the planning pack, section 7.1: one Dokploy VPS runs frontend + api + worker + Postgres(pgvector/pgai); Cloudflare provides DNS/TLS/WAF + R2 for attachments and nightly DB backups; QBO/Gmail/Vertex AI are called as APIs. How that is wired (Dockerfiles, `deploy/docker-compose.yml`, Dokploy + Doppler): `docs/DEPLOY.md`.
