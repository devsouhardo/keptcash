# Test strategy

TDD repo: the failing test comes before the implementation, per issue. Three
layers, each with one job. No smoke-test sprawl; every test earns its place.

## Layers

| Layer | Lives in | Runs | Asserts |
|---|---|---|---|
| Unit/integration (pytest) | `backend/tests/` | `cd backend && uv run pytest` | One module's contract: state machine transitions, matching math, scoping layer, classifiers' plumbing |
| System e2e (Playwright) | `e2e/tests/` | `cd e2e && doppler run -- pnpm test` (stack up first) | Whole flows through the real UI + API + Postgres + worker; layered client → server → product assertions |
| AI evals | `backend/evals/` | CI + on prompt/model change | Classification accuracy, draft grounding hard-fail, injection resistance — gates in planning pack §14 |

Frontend has no separate unit-test suite for now: strict `tsc` + build + e2e
cover it. Add component tests only when a component's logic outgrows e2e reach.

`scripts/lint-invariants.sh` (run by `scripts/checks.sh` and CI) turns the
golden rules into greps: a `state =` write outside `engine/state.py`, an
`audit_log` mutation, a `/ 100` outside the display formatter, an explicit
`any`, a bare `except`. Each hit prints the fix.

## The e2e suite: what green means

**A green run means the site worked for a real user with no server error.**
Every spec signs in through Clerk's real UI (password + TOTP), drives the
screens as a staffer/manager/admin would, and checks each result three ways:
the screen, the API, and the row in Postgres. On top of that:

- `e2e/helpers/test.ts` is the suite's `test`: any **5xx** from web or api, or
  any **uncaught browser error**, during any spec fails that spec with the URL.
- `services.spec.ts` fails when a **dependency is down**: api/db, the worker and
  each recurring loop, the vectorizer schema, the connected QuickBooks/Gmail/
  Nylas mailboxes (per this environment's credentials), the LLM, the Nylas key.
- `deploy-smoke.spec.ts` checks the **deployed site** (Dokploy, `keptcash.tuiber.com`)
  read-only: healthz, the auth gate, anonymous api → 401. `E2E_DEPLOY_URL=off` skips it.
- `planned.spec.ts` holds the specs for v1 surfaces **not built yet** (customer
  detail, live dashboard KPIs, a flag-dispute control, notifications) as
  `test.fixme` — they report as skipped with the reason; delete the fixme line
  when the feature lands.

### Accounts

Hardcoded once in `e2e/helpers/session.ts` `ACCOUNTS`, created by
`scripts/dev-local.sh seed` (`backend/app/seed_dev.py`) in the Clerk dev instance:

| Account | Role | Used for |
|---|---|---|
| `staff@dev.example.com` | staff | the daily driver: queue, approvals, payments, flagging disputes |
| `manager@dev.example.com` | manager | plus disputes, audit log, QBO sync, Nylas mailbox actions |
| `admin@dev.example.com` | admin | plus connecting data sources |
| `mfa-expired@dev.example.com` | staff, unenrolled, past grace | the MFA banner + 403 path only |

Password and TOTP secret default in that file (dev instance only);
`SEED_ADMIN_PASSWORD` / `E2E_TOTP_SECRET` override them. `authedContext()` logs
each role in once per run through the real UI and reuses the storage state; no
token/cookie bypass, ever.

### Layout

```
e2e/helpers/
  session.ts   real Clerk login + TOTP per role; ACCOUNTS; authedContext()
  api.ts       signedIn(), api()/apiRequest()/apiPost() with a fresh token, auditFor(), usd()
  seed.ts      Seed: customer → invoice → case → communication/approval/promise/dispute/payment/contact/document/job; cleanup()
  db.ts        sql() via psql; deleteSeededCustomers()
  test.ts      the suite's `test` (5xx / pageerror gate)
  env.ts       sandbox guards; gmail.ts / qbo.ts drive the REAL test mailbox and sandbox company from outside the app
e2e/tests/
  smoke, shell, auth, mfa, navigation, rbac          the shell: login, roles, every screen, tenant isolation
  dashboard, invoices, cases, approvals, disputes,   each screen's flows, edge cases and half-flows
  payments, communications, analytics, audit-agent,
  integrations
  engine-loop, lifecycle                              the worker loop (jobs queued on demand) and one case cradle to grave
  services, deploy-smoke                              is everything up
  qbo-sync, qbo-live, email-loop, nylas-loop, rag,    live: real QuickBooks sandbox, Gmail test mailbox, Nylas, embeddings
  acceptance                                          planning pack §17 verbatim (@nightly — see below)
  planned                                             fixme'd specs for surfaces not built yet
```

### Conventions

- **Seed what no user flow can create.** A synced invoice, a delivered reply,
  an LLM draft: those rows come from `Seed` (unique `e2e-<stamp>` tags, cleaned
  up in `afterAll`). Everything after that is driven through the real UI, API
  or worker. A case is *inserted* in its state (the DB guard only lets
  `transition()` change it).
- **Drive the worker, don't wait for it.** `seed.job("open_cases")` queues the
  same row the scheduler would; the real worker (5s poll) runs it. Specs poll
  the API/audit with `expect.poll` and budgets sized to the queue.
- **Layered assertions.** Screen text is compared to the API body (formatted
  with the suite's own `usd()`, never `frontend/lib/money.ts`), and writes are
  confirmed in Postgres and in `audit_log`.
- **Half flows and stale screens are flows.** Abandoned edits, empty inputs,
  double submits (Idempotency-Key), acting on a case a colleague already
  decided, deep links to gone rows — each has a spec and an expected message.
- **`@nightly` is the one exception to "the gate runs everything".** Tag a
  `test.describe` with it only when the spec's cost is minutes of waiting on
  real external schedules that no amount of tuning removes — today that is
  `acceptance` alone (§17 waits out the worker's own qbo_sync/open_cases/
  gmail_poll crons on purpose, ~18 min). `pnpm test` filters the tag out;
  `.github/workflows/acceptance.yml` is then the ONLY thing that runs it, so
  tagging a spec without a job that executes it deletes its coverage.
- A red test is triaged (real bug / stale test / env), never assertion-loosened.
- New feature PR = new or extended spec. The suite compounds.
- `e2e/test-results/`, `playwright-report/`, `evidence/` are output, never committed.

### External services: real sandboxes, guarded

Team decision: e2e runs against **real sandbox accounts** — no fake connector
implementations. Credentials come from **Doppler** (project `keptcash`;
`scripts/checks.sh` and `doppler run -- pnpm test` inject them), `.env` as the
no-doppler fallback, Actions secrets synced from Doppler `dev` in CI. Specs that need a service
name the missing prerequisite in a loud skip; they never silently pass.

| Service | Spec(s) | Needs |
|---|---|---|
| QuickBooks sandbox | `qbo-sync`, `qbo-live`, `acceptance` | `QBO_ENVIRONMENT=sandbox` (guarded), `E2E_QBO_SANDBOX_REALM_ID`, `E2E_QBO_REFRESH_TOKEN`, the app's `QBO_CLIENT_ID/SECRET`, and the tenant connected (`connect-sandbox`) |
| Gmail test mailbox | `email-loop`, `acceptance` | `E2E_GMAIL_TEST_ADDRESS` (must look like a test mailbox), `E2E_GMAIL_TEST_REFRESH_TOKEN`, `GOOGLE_CLIENT_ID/SECRET`; the ONLY address automated sends may reach |
| Nylas (tenant mailbox, hosted mailbox) | `nylas-loop`, `integrations`, `services` | `NYLAS_API_KEY` etc. and a connected Nylas mailbox on the dev tenant |
| Gemini (LLM, embeddings) | `services`, `rag`, the AI half of `nylas-loop`/`acceptance` | `GEMINI_API_KEY` with billing; without it the AI steps fail with the provider's message |
| Deployed site (Dokploy) | `deploy-smoke` | network; `E2E_DEPLOY_URL` (default `https://keptcash.tuiber.com`, `off` to skip) |

Sandbox data is shared and mutable: specs create **their own** uniquely-named
records (`e2e-<timestamp>` prefixes), assert on those, and clean up.

### Connecting the sandboxes (`connect-sandbox`)

The live specs need the **tenant's own** connections in `integrations`, which
the OAuth callbacks normally write after a human clicks through a consent
screen. `db-reset` drops them, and a fresh machine or cloud box has never had
them — so those specs skip, and the suite looks green while proving nothing.

```
scripts/dev-local.sh connect-sandbox     # after `seed`, and after every `db-reset`
```

It exchanges the long-lived refresh tokens already in Doppler
(`E2E_QBO_REFRESH_TOKEN`, `E2E_GMAIL_TEST_REFRESH_TOKEN`) for the same stored
credential the callback would persist. Dev only: it refuses a production
`QBO_ENVIRONMENT`. `setup.sh` (cloud boxes) runs it automatically. The Nylas
hosted mailbox is created once per tenant from Integrations (hosted grants are
capped per Nylas application).

Those refresh tokens are grants, and grants expire — an Intuit one lasts ~100
days. When it lapses nothing warns you: `connect-sandbox` fails, the CI step
downgrades that to a `::warning::`, and the live QBO specs go back to skipping.
To ask each provider how much life its grant has left, without a database or a
seeded tenant:

```
doppler run -- uv run python -m app.connect_sandbox --check   # from backend/
```

It prints days remaining per provider and exits non-zero if any grant is
refused. `domains/sandbox-grants/README.md` is the loop that watches this.

Re-minting: check first whether the **live app's own connection** (whatever local/deployed
tenant you've actually been using) is still alive — QBO's refresh token rotates on every live
use, so the dev tenant's own DB-stored token and Doppler's static `E2E_QBO_REFRESH_TOKEN` (used
only by `connect-sandbox`/CI) are independent consumers of the same grant, and either one
refreshing can silently invalidate the other's copy (issue #201). If the live connection is
still healthy, there's no need for a new Intuit consent screen — pull its current
`refresh_token`/`realm_id` straight out of the tenant's `integrations` row (decrypt with
`APP_ENCRYPTION_KEY`) and push that to Doppler. Only fall back to a real human OAuth round trip
through the app's own Connect flow (Integrations → Connect QuickBooks, as `admin@dev.example.com`)
if the live connection is *also* dead — issue #171 has that recipe. Two gotchas if you do:
Intuit's app config needs `http://localhost:8000/integrations/qbo/callback` registered as a
redirect URI, or the consent screen fails with `invalid redirect_uri`; and on an old, long-lived
`dev-local` Postgres volume, the seeded `admin@dev.example.com` row's `mfa_enrolled` mirror flag
can be stale (Clerk's webhook never reaches `localhost`, so it never flips) past its 7-day grace,
which 403s `/me`/`/integrations` even after a real TOTP login — flip `mfa_enrolled = true` for
that row directly in the local DB if you hit it; it's a local-dev-only artifact, not a real gate.

### Running

```
cd e2e && doppler run -- pnpm test                       # the gate: everything except @nightly
cd e2e && doppler run -- pnpm exec playwright test tests/approvals.spec.ts   # one screen
cd e2e && doppler run -- pnpm test:acceptance            # §17 only, ~18 min, real QBO + real mail
```

## Cloud boxes: one isolated stack per agent (crabbox)

`scripts/dev-local.sh` gives one local stack; parallel agents collide on its
ports and its one database. `cbx.sh` leases a box running the whole stack from
`setup.sh` (own Postgres + vectorizer, api, worker, web, in-box Chrome), so a
loop can verify with the laptop idle. Two providers, chosen in `.crabbox.yaml`:

| Provider | When | Notes |
|---|---|---|
| `ssh` (default) — the tuiber VPS, `crabbox@46.62.232.186` | live specs, anything that needs the internet | Full egress, no exec cap. **One lease per host.** Production Dokploy runs on the same box, so the stack uses ports **3100/8100/5533** (`cbx.sh` passes them; Dokploy owns 3000). Data volume is kept between runs. One-time tools: `ssh crabbox 'bash -s' < devbox/vps-bootstrap.sh`. **Collaborator keys go on the `crabbox` user**, not `lcteam` — that account is the box's shared no-sudo runner (its own rootless docker, mise toolchain, `~/work`); `lcteam` is the admin/Dokploy account. |
| `daytona` (`CBX_PROVIDER=daytona`) — snapshot `keptcash-test` | many parallel boxes, seeded/worker specs only | Isolated per lease, but its egress resets TLS to Hetzner/Fastly/AWS hosts (Intuit, Nylas, the deployed site), so live specs skip or fail there. Snapshot: `daytona snapshot create keptcash-test --dockerfile devbox/Dockerfile --context devbox --cpu 4 --memory 8 --disk 10` after `daytona login`; auth via `DAYTONA_API_KEY` (Doppler `keptcash/dev` or `~/.config/crabbox/env`). |

One-time: `brew install openclaw/tap/crabbox` (+ `daytonaio/cli/daytona` for that
provider). Every verb runs under `doppler run --` so the secrets named in
`.crabbox.yaml` `env.allow` are forwarded over SSH (never synced, never in git).
Boxes have no gcloud ADC, so the LLM there authenticates with `GEMINI_API_KEY`.
`setup.sh` seeds the Clerk dev users and replays the sandbox refresh tokens, so
the live QBO/Gmail specs run on the box too.

```
doppler run -- bash cbx.sh up vps            # lease + setup.sh → STACK READY
doppler run -- bash cbx.sh e2e vps           # the Playwright suite, on the box (WEB_URL/API_URL set for you)
bash cbx.sh tunnel vps &                     # localhost:3000 / :8000 → the box's stack
bash cbx.sh pw vps -- open http://localhost:3100   # drive it with playwright-cli
bash cbx.sh get vps /tmp/shot.png evidence/shot.png
doppler run -- bash cbx.sh down vps          # always: stops the stack, releases the lease
```

`bash setup.sh` also boots the same stack locally (idempotent; `WEB_PORT`,
`API_PORT`, `DB_PORT` override the dev-local ports), so the two never drift.
Commit before `up`: a clean tree syncs in about a second.
