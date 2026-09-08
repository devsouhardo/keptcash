## What changed
<!-- 1-3 lines. Link the issue: Closes #NN -->

## Task verified (per docs/VERIFICATION.md)
<!-- Each acceptance criterion from the issue, with what you OBSERVED against the running app.
     Embed evidence: screenshot inline, video linked. "Tests pass" alone is not verification. -->

## Regression guardrails
- [ ] `scripts/lint-invariants.sh`
- [ ] `cd backend && uv run ruff check . && uv run pytest`
- [ ] `cd frontend && pnpm typecheck && pnpm build`
- [ ] `cd e2e && pnpm test` (stack up via `scripts/dev-local.sh up`)

<!-- Check a box ONLY if you ran the command in this session and it passed. -->

## How to reproduce
<!-- scripts/dev-local.sh up && <exercise steps> -->
