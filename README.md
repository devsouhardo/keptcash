# AI Cash Recovery

AI accounts-receivable employee: diagnoses why each overdue invoice is unpaid, drafts the targeted collection email (human clicks send in v1), tracks promises and disputes, matches payments, and reports one number: dollars recovered.

**Status: pre-code.** All planning is done; implementation has not started.

## Docs (read before coding)

- **Planning pack** — [`docs/index.html`](docs/index.html) (hosted: https://pp.tuiber.com/lwhkqqs4os1p). Problem, solution, scope, system design, data model, API, state machine, policy, security, eval plan, roadmap, acceptance criteria.
- **Draft schema** — [`docs/schema.sql`](docs/schema.sql). Concrete DDL for the v1 data model.
- **Dev setup** — [`docs/SETUP.md`](docs/SETUP.md). Prerequisites, credentials, env vars.
- **Interactive diagrams** — `docs/diagrams/*.html` (architecture, workflow, sequence, dataflow, lifecycle) with editable JSON specs alongside.

## Planned layout

```
backend/    FastAPI + Postgres (schema.sql), engine worker, connectors
frontend/   Next.js + TypeScript dashboard
docs/       everything above
```

## v1 in one line

QuickBooks + Gmail sync, blocker diagnosis with evidence, grounded drafts behind a human-send gate, promise tracking, exact payment matching, append-only audit. Two engineers, eight weeks to pilot.
