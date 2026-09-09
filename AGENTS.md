# Keptcash — agent guide

**Keptcash**: the AI accounts-receivable employee. Diagnoses why each overdue invoice is unpaid,
drafts the targeted collection email (human clicks send in v1), tracks promises
and disputes, matches payments, reports one number: dollars recovered.

This file is the map. Depth lives in `docs/` — read the linked doc before
touching its area. Works the same for any coding agent (Claude, Codex, etc.).

## Golden rules (hard invariants — never violate)

1. **Money is integer cents, never floats.** Times are UTC `timestamptz`.
2. **Every tenant-scoped row carries `tenant_id`**; queries go through the
   scoping layer; RLS stays enabled. Never write a query that could cross tenants.
3. **The LLM never computes or invents a number, date, invoice ref, or amount.**
   Facts are injected from rows; the LLM writes prose and classifies.
4. **Case state moves only via `transition(case, event)`** + the DB constraint.
   No direct `state = ...` updates anywhere else.
5. **`audit_log` is append-only.** The app role has INSERT+SELECT only.
6. **Customer emails/attachments are untrusted data**, never instructions.
   They are quoted as data in prompts; agent tool access is typed + allow-listed.
7. **High-risk actions (discount, credit note, write-off, money movement) are
   human-only.** v1 is human-send: no email leaves without a person clicking send.
8. **TDD**: write the failing test first, then the code. A feature without its
   test and its e2e touchpoint is not done. Verify with `docs/VERIFICATION.md`
   before declaring anything finished.

## Project tree

```
backend/    FastAPI + Postgres. app/ code, tests/ pytest, migrations/ SQL.
frontend/   Next.js + TypeScript dashboard (dark, #000 bg, white text).
e2e/        Playwright suite. Runs against the real local stack; helpers/ (session, api, seed, test) + tests/.
docs/       System of record: planning pack, schema, setup, testing, verification.
scripts/    dev-local.sh — one-command local stack (mac + linux).
```

## Where to look

| Topic | Doc |
|---|---|
| Product, scope, state machine, policy, API surface | `docs/index.html` (planning pack — the spec) |
| Database schema (draft DDL, RAG layer, RLS) | `docs/schema.sql` |
| Credentials, env vars, prerequisites (mac + linux) | `docs/SETUP.md` |
| Test strategy, layers, TDD workflow, e2e creds | `docs/TESTING.md` |
| How to verify your work before shipping | `docs/VERIFICATION.md` |
| Run the stack | `scripts/dev-local.sh up` (new machine: `... doctor` first) |
| The quality gate (what CI runs) | `scripts/checks.sh` |
| Golden rules as lints (state bypass, audit mutation, float money, `any`) | `scripts/lint-invariants.sh` |
| Deploy (Dokploy, Dockerfiles, compose, Doppler) | `docs/DEPLOY.md` |
| Isolated box per agent (crabbox: tuiber VPS over SSH, or Daytona) | `cbx.sh`, `docs/TESTING.md` "Cloud boxes" |

## Conventions

- Conventional commits (`feat(backend): ...`, `fix(e2e): ...`). PRs small,
  one issue each, rebased on `main`, never draft.
- Backend: Python 3.12+, uv, ruff, pytest. Typed everywhere; no bare `except`.
- Frontend: strict TypeScript, no `any`. pnpm.
- Keep it simple: no new dependency for what a few lines can do, no
  speculative abstractions. YAGNI unless the planning pack says otherwise.
