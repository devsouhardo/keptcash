#!/usr/bin/env bash
#
# checks.sh — THE quality gate, one definition. Runs what CI runs.
# macOS (bash 3.2) + Linux.
#
#   scripts/checks.sh            # backend lint+tests, frontend typecheck+build, e2e
#   scripts/checks.sh --no-e2e   # skip e2e (when the stack isn't up)
#
# Every issue's Verify section, docs/VERIFICATION.md, and the /verify skill
# mean THIS. If the gate ever needs to change, change it here and in
# .github/workflows/ci.yml together.
#
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
run_e2e=1
[ "${1:-}" = "--no-e2e" ] && run_e2e=0

echo "== script syntax =="
bash -n "$ROOT/scripts/dev-local.sh"
bash -n "$ROOT/scripts/checks.sh"

echo "== backend: ruff + pytest =="
( cd "$ROOT/backend" && uv run ruff check . && uv run pytest )

echo "== frontend: typecheck + build =="
( cd "$ROOT/frontend" && pnpm typecheck && pnpm build )

if [ "$run_e2e" -eq 1 ]; then
  echo "== e2e (stack must be up: scripts/dev-local.sh up) =="
  RUN=""
  if command -v doppler >/dev/null 2>&1 && [ -n "$(cd "$ROOT" && doppler configure get project --plain 2>/dev/null)" ]; then
    RUN="doppler run -- "
  fi
  ( cd "$ROOT/e2e" && ${RUN}pnpm test )
else
  echo "== e2e SKIPPED (--no-e2e) — run before any PR =="
fi

echo "ALL CHECKS GREEN"
