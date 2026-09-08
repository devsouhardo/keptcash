# Verification SOP (any coding agent, any model)

You do not declare work done. You **prove** it. This is the repo's contract for
every task, sized so any agent — Claude, Codex, or a human — can follow it.

## The loop

1. **Branch first.** Never commit to `main`. Branch name: `feat/<issue-number>-<slug>`.
2. **Failing test first (TDD).** Before implementation, write the test the issue
   names (pytest for backend, Playwright spec in `e2e/tests/` for flows). Run it.
   **It must fail.** If it passes before you write code, the test is wrong.
3. **Implement** until that test passes. Touch only the files the issue lists.
4. **Regression sweep** — one command, from repo root (the canonical gate; CI runs the same):
   ```
   scripts/checks.sh                 # stack must be up: scripts/dev-local.sh up
   ```
   (`--no-e2e` mid-development; never for the pre-PR run. It expands to:
   `scripts/lint-invariants.sh` (the golden rules as greps, each hit prints its
   fix), backend `ruff`+`pytest`, frontend `tsc`+`next build`, e2e `playwright test`.)
   Red is information: real bug → fix code; stale test → update only if the issue
   changed that contract. **Never weaken or delete an assertion to go green.**
5. **Drive the real app.** Bring the stack up (`scripts/dev-local.sh up`), walk
   the issue's Acceptance criteria against `http://localhost:3000` /
   `http://localhost:8000` exactly as a user would. Capture a screenshot (UI) or
   response body (API) into `evidence/` (gitignored).
6. **PR with proof.** Open a real PR (not draft), rebased on `main`, titled with
   a conventional-commit summary. Body: what changed (1-3 lines), the acceptance
   criteria with observed results, the evidence, and repro steps.

Claude Code users: `/verify` (`.claude/skills/verify/SKILL.md`) automates
steps 4-6 with an independent verifier sub-agent. Other agents follow this file
manually — same bar.

## Hard rules

- The issue's **Out of scope** section is a wall. Do not refactor, rename, or
  "improve" anything outside the listed files. If you believe something outside
  scope is broken, say so in the PR body; do not fix it.
- Never touch: production credentials, real (non-sandbox) QuickBooks companies,
  any mailbox that is not the designated test address (`docs/TESTING.md`).
- Never mark a checklist item done without having run its command in this session.
- If you cannot make the test pass after honest attempts, open the PR as
  **draft** with the failing state described — do not force-push guesses.
