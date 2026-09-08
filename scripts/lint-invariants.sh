#!/usr/bin/env bash
#
# lint-invariants.sh — AGENTS.md's golden rules as mechanical checks.
# Each rule greps for the one pattern that would violate it and prints the fix
# next to the hit, so a red line tells the reader (human or agent) what to do.
# Runs in scripts/checks.sh and CI; no dependencies beyond grep.
#
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fail=0
hit() { # hit <rule> <fix> <grep args...>
  local rule="$1" fix="$2"; shift 2
  local out
  # Comment lines are prose, not code: drop `// …`, `# …`, `* …` hits.
  if out="$(grep -rnE "$@" 2>/dev/null | grep -vE '^[^:]+:[0-9]+:\s*(//|#|\*|/\*)')" && [ -n "$out" ]; then
    printf '\n✗ %s\n  fix: %s\n%s\n' "$rule" "$fix" "$(printf '%s\n' "$out" | sed 's/^/    /')"
    fail=1
  fi
}

# 4. Case state moves only via transition(). Any other UPDATE of `state` is a bypass.
hit "collection_cases.state is updated outside engine/state.py (golden rule 4)" \
    "call engine.state.transition(conn, case_id, Event.X, actor=...) instead of writing state" \
    --include='*.py' -e 'set\s+state\s*=' "$ROOT/backend/app" --exclude=state.py

# 5. audit_log is append-only: the app never updates or deletes it.
hit "audit_log is mutated in app code (golden rule 5)" \
    "append a new audit row; history is never edited (the DB trigger will reject this anyway)" \
    --include='*.py' -e '(update|delete\s+from)\s+audit_log' "$ROOT/backend/app"

# 1. Money is integer cents. Any /100 outside the one display formatter is a float leak.
hit "cents are divided by 100 outside the display formatter (golden rule 1)" \
    "keep integer cents; format only in engine/draft.py format_usd (backend) or lib/money.ts formatCents (frontend)" \
    --include='*.py' -e '/\s*100(\.0)?\b' "$ROOT/backend/app" --exclude=draft.py --exclude=grounding.py
hit "cents are divided by 100 outside frontend/lib/money.ts (golden rule 1)" \
    "import formatCents from @/lib/money instead of dividing here" \
    --include='*.ts' --include='*.tsx' -e '/\s*100\b' "$ROOT/frontend/app" "$ROOT/frontend/lib" --exclude=money.ts

# Strict TypeScript: `any` is the enemy (AGENTS.md conventions).
hit "explicit 'any' in TypeScript" \
    "type it (unknown + a narrowing check, or a real shape); tsc strict does not catch explicit any" \
    --include='*.ts' --include='*.tsx' -e '(:\s*any\b|as\s+any\b|<any>)' "$ROOT/frontend/app" "$ROOT/frontend/lib" "$ROOT/e2e/tests" "$ROOT/e2e/helpers"

# Typed everywhere: no bare except (ruff E722 is not in the selected rule set).
hit "bare 'except:' in backend code" \
    "catch the specific exception(s); a bare except hides bugs as queue noise" \
    --include='*.py' -e '^\s*except\s*:' "$ROOT/backend/app"

if [ "$fail" -eq 0 ]; then
  echo "invariants: ok"
else
  exit 1
fi
