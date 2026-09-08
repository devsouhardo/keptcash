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
bash -n "$ROOT/scripts/lint-invariants.sh"

echo "== invariants (AGENTS.md golden rules as lints) =="
bash "$ROOT/scripts/lint-invariants.sh"

echo "== backend: ruff + pytest =="
( cd "$ROOT/backend" && uv run ruff check . && uv run pytest )

echo "== frontend: typecheck + build =="
# Build into a SEPARATE tree. `next build` and `next dev` both default to
# frontend/.next, so building while dev-local.sh's web server is up rewrites the
# tree it is serving from: the process survives but answers MODULE_NOT_FOUND
# until restarted, and the e2e leg below then fails on specs unrelated to
# whatever changed — the gate breaking its own last step.
#
# Restarting the dev server afterwards fixes the corruption but leaves it cold,
# and `next dev` compiles routes on first request, which is its own source of
# flaky failures. Not touching it at all is the only option that avoids both.
#
# `next build` also rewrites tsconfig.json and next-env.d.ts to point at
# whichever distDir it used, so snapshot and restore them: otherwise every local
# run would leave the tree dirty and fight with CI, which builds to .next.
FE="$ROOT/frontend"
_fe_snapshot="$(mktemp -d)"
cp "$FE/tsconfig.json" "$FE/next-env.d.ts" "$_fe_snapshot/" 2>/dev/null || true
restore_fe_config() {
  cp "$_fe_snapshot/tsconfig.json" "$FE/tsconfig.json" 2>/dev/null || true
  cp "$_fe_snapshot/next-env.d.ts" "$FE/next-env.d.ts" 2>/dev/null || true
  rm -rf "$_fe_snapshot"
}
trap restore_fe_config EXIT
( cd "$FE" && pnpm typecheck && NEXT_DIST_DIR=.next-build pnpm build )
restore_fe_config
trap - EXIT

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
