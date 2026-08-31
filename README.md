# Keptcash

**Keptcash** (keptcash.com) — the AI accounts-receivable employee by Ledgercross AI: diagnoses why each overdue invoice is unpaid, drafts the targeted collection email (human clicks send in v1), tracks promises and disputes, matches payments, and reports one number: dollars recovered. Cash, kept.

**Status: harness ready, features via GitHub issues.** Planning done, skeletons + test/verify harness in place; every feature is a granular issue built TDD-style.

## Quick start (mac + linux)

```
scripts/dev-local.sh doctor            # new machine: tool checks with fix hints
doppler login && doppler setup --no-interactive   # secrets (project keptcash)
scripts/dev-local.sh install           # first run: backend, frontend, e2e deps
scripts/dev-local.sh up                # Postgres :5433, api :8000, web :3000
scripts/checks.sh                      # the quality gate incl. e2e
```

Prerequisites: docker (Docker Desktop / OrbStack on mac), tmux, uv, pnpm, doppler. All installable via `brew`.

## Docs (read before coding)

- **Agent guide / map** — [`AGENTS.md`](AGENTS.md). Golden rules, tree, where to look. Start here (any coding agent).
- **Planning pack** — [`docs/index.html`](docs/index.html) (hosted: https://pp.tuiber.com/lwhkqqs4os1p). Problem, solution, scope, system design, data model, API, state machine, policy, security, eval plan, roadmap, acceptance criteria, deferred spec.
- **Draft schema** — [`docs/schema.sql`](docs/schema.sql). Concrete DDL; auto-applied to the local db on first `up`.
- **Dev setup** — [`docs/SETUP.md`](docs/SETUP.md). Prerequisites, credentials, env vars.
- **Testing** — [`docs/TESTING.md`](docs/TESTING.md). TDD workflow, layers, real-sandbox e2e rules.
- **Verification** — [`docs/VERIFICATION.md`](docs/VERIFICATION.md). How every task proves itself before a PR.
- **Interactive diagrams** — `docs/diagrams/*.html` (architecture, workflow, sequence, dataflow, lifecycle).

## Layout

```
backend/    FastAPI + Postgres. app/ code, tests/ pytest.
frontend/   Next.js + TypeScript dashboard.
e2e/        Playwright system suite (runs against the live stack).
scripts/    dev-local.sh — one-command stack.
docs/       everything above
```

## v1 in one line

QuickBooks + Gmail sync, blocker diagnosis with evidence, grounded drafts behind a human-send gate, promise tracking, exact payment matching, append-only audit. Two engineers, eight weeks to pilot.
