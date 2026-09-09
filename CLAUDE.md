@AGENTS.md

## Knowledge base (full model: `ARCHITECTURE.md`)
**Artifacts** are global, foldered by **kind** — `signals/` (feedback, ideas, observations).
Committed work starts as a backlog line in the owning domain's `README`; promote to a `task` kind
only once that outgrows the README. `domain:` is a frontmatter field (a list), never a folder.
**Domains** (`domains/*/`) are agent loops whose `README` holds the loop's **state** —
goal/context, current focus, a `## Timeline`, and **links** to its artifacts (it points to them,
never contains them). Body = main text + optional append-only `## Timeline`. Each folder's
`README` is its schema.

Note: this repo already has a project `docs/` (the planning pack, schema, setup/testing docs —
see the table above). The knowledge-base `docs` kind is **not** set up here to avoid colliding
with it; durable KB knowledge goes in a domain's README or a `signal` until that's resolved.

**Reuse before creating** (earn the structure, don't pre-build):
- **Kind** — start with just `signal`. Add a new kind only if it has its own status machine
  **and** queryable fields **and** body shape. Otherwise it's a `signal`.
- **Domain** — default to a `domain:` tag on an existing one; spin up a new domain only when
  it's a separable workstream with its own cadence/owner (use the `new-loop` skill).

- **`LOG.md`** — global feed; **append ONE line right before the commit/PR that ships major
  work** (`## YYYY-MM-DD · title · #tags` + `What:`/`Refs:`). Detail → each artifact's `## Timeline`.

Kinds (now): signal.
Domains (now): foundation-chain, frontend-auth, l1-screens, qbo-sync, l2-case-engine,
l3-conversation-engine, l4-payments-rag-evals, e2e-ci-watch, ci-secrets,
sandbox-grants, embedding-pipeline.
