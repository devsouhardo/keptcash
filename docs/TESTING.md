# Test strategy

TDD repo: the failing test comes before the implementation, per issue. Three
layers, each with one job. No smoke-test sprawl; every test earns its place.

## Layers

| Layer | Lives in | Runs | Asserts |
|---|---|---|---|
| Unit/integration (pytest) | `backend/tests/` | `cd backend && uv run pytest` | One module's contract: state machine transitions, matching math, scoping layer, classifiers' plumbing |
| System e2e (Playwright) | `e2e/tests/` | `cd e2e && pnpm test` (stack up first) | Whole flows through the real UI + API + Postgres; layered client → server → product assertions |
| AI evals | `backend/evals/` (arrives with the eval issue) | CI + on prompt/model change | Classification accuracy, draft grounding hard-fail, injection resistance — gates in planning pack §14 |

Frontend has no separate unit-test suite for now: strict `tsc` + build + e2e
cover it. Add component tests only when a component's logic outgrows e2e reach.

## External services: real sandboxes, guarded

Team decision: e2e runs against **real sandbox accounts** — no fake connector
implementations.

- **QuickBooks**: one shared sandbox company on the team's Intuit developer app.
  `QBO_ENVIRONMENT` must be `sandbox`; `e2e/helpers/env.ts` `requireSandbox()`
  refuses anything else. Realm id via `E2E_QBO_SANDBOX_REALM_ID`.
- **Gmail**: one dedicated test Google account plays the tenant mailbox
  (`E2E_GMAIL_TEST_ADDRESS`). Never a personal or customer mailbox — the guard
  rejects addresses that don't look like a test account.
- Credentials: from **Doppler** (project `keptcash`; `scripts/checks.sh` and
  `doppler run -- pnpm test` inject them — see `docs/SETUP.md`), with a local
  `.env` as the no-doppler fallback; in CI from GitHub Actions secrets. Specs
  that need externals call `requireSandbox()` and fail loudly when creds are
  missing — they never silently pass.
- Sandbox data is shared and mutable: specs create **their own** uniquely-named
  records (`e2e-<timestamp>` prefixes) and assert on those, never on ambient data.

### Connecting the sandboxes (`connect-sandbox`)

The live specs (`qbo-sync`, `email-loop`, `acceptance`) need the **tenant's own**
connections in `integrations`, which the OAuth callbacks normally write after a
human clicks through a consent screen. `db-reset` drops them, and a fresh machine
has never had them — so those specs skip, and the suite looks green while proving
nothing.

```
scripts/dev-local.sh connect-sandbox     # after `seed`, and after every `db-reset`
```

It exchanges the long-lived refresh tokens already in Doppler
(`E2E_QBO_REFRESH_TOKEN`, `E2E_GMAIL_TEST_REFRESH_TOKEN`) for the same stored
credential the callback would persist, reusing the connectors' own token builders
so the two cannot drift. Dev only: it refuses a production `QBO_ENVIRONMENT`, and
it stops rather than storing a Gmail grant that is missing a required scope.

## Auth in e2e

One spec proves the real login flow. Every other spec uses
`e2e/helpers/session.ts` (`authedContext`) — a real login executed once, storage
state reused. No token/cookie bypass, ever.

It logs in as the seeded dev users (`backend/app/seed_dev.py`, `*@dev.example.com`,
shared `SEED_ADMIN_PASSWORD`, TOTP from `E2E_TOTP_SECRET`). Seed a fresh local db
once with `scripts/dev-local.sh seed`; CI runs the same module before e2e.

## Rules

- A red test is triaged (real bug / stale test / env), never assertion-loosened.
- New feature PR = new or extended spec. The suite compounds.
- `e2e/test-results/`, `playwright-report/`, `evidence/` are output, never committed.

## Cloud boxes: one isolated stack per agent (crabbox + Daytona)

`scripts/dev-local.sh` gives one local stack; parallel agents collide on its
ports and its one database. `cbx.sh` leases a **fresh Daytona box per agent**
running the whole stack from `setup.sh` (own Postgres + vectorizer, api, worker,
web, in-box Chrome), so several loops can verify at once with the laptop idle.

One-time: `brew install openclaw/tap/crabbox daytonaio/cli/daytona`. crabbox
authenticates with `DAYTONA_API_KEY` (Doppler `keptcash/dev`, or a machine-local
`~/.config/crabbox/env` that `cbx.sh` sources; key `crabbox-keptcash`, scoped to
sandboxes + snapshots). Building the snapshot needs the CLI logged in
(`daytona login`, browser OAuth):

```
daytona snapshot create keptcash-test --dockerfile devbox/Dockerfile --context devbox \
  --cpu 4 --memory 8 --disk 10
```

Every verb runs under `doppler run --` so the secrets named in `.crabbox.yaml`
`env.allow` are forwarded over SSH (never synced, never in git). The box has no
gcloud ADC, so the LLM there authenticates with `GEMINI_API_KEY`.

```
doppler run -- bash cbx.sh up demo          # lease + setup.sh → STACK READY
doppler run -- bash cbx.sh e2e demo         # the Playwright suite, on the box
bash cbx.sh tunnel demo &                   # localhost:3000 / :8000 → the box
bash cbx.sh pw demo -- open http://localhost:3000   # drive it with playwright-cli
bash cbx.sh get demo /tmp/shot.png evidence/shot.png
bash cbx.sh down demo                       # always: Daytona does not auto-stop
```

`bash setup.sh` also boots the same stack locally (idempotent), so the two
never drift. Commit before `up`: a clean tree syncs in about a second.
