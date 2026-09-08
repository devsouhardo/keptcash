#!/usr/bin/env bash
#
# dev-local.sh — bring the Keptcash local stack up in one command.
# Works on macOS (bash 3.2) and Linux.
#
# Usage:
#   scripts/dev-local.sh doctor        # check tools/versions/arch, with fix hints (run this first on a new machine)
#   scripts/dev-local.sh install       # first-run: install all deps (backend, frontend, e2e)
#   scripts/dev-local.sh up            # start Postgres + api + web (idempotent)
#   scripts/dev-local.sh down          # stop the dev servers (leaves Postgres running)
#   scripts/dev-local.sh down --all    # also stop Postgres
#   scripts/dev-local.sh status        # window list + port check
#   scripts/dev-local.sh logs <name>   # tail a window (api | web | worker | vectorizer)
#   scripts/dev-local.sh restart <name>
#   scripts/dev-local.sh attach        # attach to the tmux session
#   scripts/dev-local.sh db-reset      # DESTROYS local db volume; migrations re-apply on next 'up'
#   scripts/dev-local.sh seed          # seed the Clerk dev org + local users (idempotent; e2e needs it)
#   scripts/dev-local.sh connect-sandbox  # connect the QBO/Gmail sandboxes from Doppler, so live e2e runs (re-run after db-reset)
#
# Services: db (Postgres+pgvector, :5433) + vectorizer (pgai worker, docker) -> api (FastAPI, :8000) -> web (Next.js, :3000) + worker
#
set -euo pipefail

SESSION="keptcash-dev"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

DB_PORT=5433
API_PORT=8000
WEB_PORT=3000

# Secrets come from Doppler (project keptcash) when the CLI is set up;
# plain env/.env is the fallback so a machine without doppler still works.
RUN=""
if command -v doppler >/dev/null 2>&1 && [ -n "$(cd "$ROOT" && doppler configure get project --plain 2>/dev/null)" ]; then
  RUN="doppler run -- "
fi

SERVERS=(
  "api|cd backend && DATABASE_URL=\${DATABASE_URL:-postgresql://app:app@localhost:5433/keptcash} ${RUN}uv run uvicorn app.main:app --reload --port 8000"
  "web|cd frontend && ${RUN}pnpm dev"
  "worker|cd backend && DATABASE_URL=\${DATABASE_URL:-postgresql://app:app@localhost:5433/keptcash} ${RUN}uv run watchfiles 'python -m app.worker' app"
)

INFRA_PORTS=(
  "postgres:5433"
  "api:8000"
  "web:3000"
)

c_reset=$'\033[0m'; c_dim=$'\033[2m'; c_grn=$'\033[32m'; c_ylw=$'\033[33m'; c_red=$'\033[31m'; c_cyn=$'\033[36m'
say()  { printf "%s\n" "$*"; }
info() { printf "${c_cyn}> %s${c_reset}\n" "$*"; }
ok()   { printf "${c_grn}+ %s${c_reset}\n" "$*"; }
warn() { printf "${c_ylw}! %s${c_reset}\n" "$*"; }
die()  { printf "${c_red}x %s${c_reset}\n" "$*" >&2; exit 1; }
port_up() { lsof -ti :"$1" -sTCP:LISTEN >/dev/null 2>&1; }

preflight() {
  command -v tmux   >/dev/null 2>&1 || die "tmux not found. Install: brew install tmux (mac) / pacman -S tmux, apt install tmux (linux)"
  command -v docker >/dev/null 2>&1 || die "docker not found. Install Docker Desktop or OrbStack (mac) / docker (linux)"
  docker info >/dev/null 2>&1        || die "Docker daemon not running. Start Docker Desktop / OrbStack."
  command -v uv     >/dev/null 2>&1 || die "uv not found. Install: brew install uv  (or curl -LsSf https://astral.sh/uv/install.sh | sh)"
  command -v pnpm   >/dev/null 2>&1 || die "pnpm not found. Install: brew install pnpm  (or corepack enable pnpm)"
  [ -d "$ROOT/backend/.venv" ]           || die "Backend deps missing. Run: scripts/dev-local.sh install"
  [ -d "$ROOT/frontend/node_modules" ]   || die "Frontend deps missing. Run: scripts/dev-local.sh install"
}

ensure_infra() {
  if ! port_up "$DB_PORT"; then
    info "starting Postgres + pgai vectorizer (docker compose)..."
  fi
  # Idempotent; also (re)starts the vectorizer worker, which needs OPENAI_API_KEY
  # (doppler / .env) to embed — without it the db still works, chunks just wait.
  ( cd "$ROOT" && ${RUN}docker compose up -d >/dev/null )
  # wait until healthy so the api's first db ping succeeds
  local i=0
  until docker compose -f "$ROOT/docker-compose.yml" exec -T db pg_isready -U app -d keptcash >/dev/null 2>&1; do
    i=$((i+1)); [ "$i" -gt 60 ] && die "Postgres did not become healthy in 60s. Check: docker compose logs db"
    sleep 1
  done
  ok "Postgres up on :$DB_PORT"
  info "applying migrations..."
  ( cd "$ROOT/backend" && DATABASE_URL="${DATABASE_URL:-postgresql://app:app@localhost:5433/keptcash}" ${RUN}uv run python -m app.migrate )
  ok "migrations applied"
}

start_window() {  # idempotent: skip if the window already exists
  local name="$1" cmd="$2"
  if tmux list-windows -t "$SESSION" -F '#{window_name}' 2>/dev/null | grep -qx "$name"; then
    warn "window '$name' already exists - leaving it alone"; return
  fi
  tmux new-window -t "$SESSION" -n "$name" -c "$ROOT"
  tmux send-keys -t "$SESSION:$name" "$cmd" C-m
}

port_check() {
  say "  Port status (${c_dim}. = still starting${c_reset}):"
  for e in "${INFRA_PORTS[@]}"; do
    nm="${e%%:*}"; pt="${e##*:}"
    if port_up "$pt"; then printf "    ${c_grn}o${c_reset} %-10s :%s\n" "$nm" "$pt"
    else                   printf "    ${c_dim}.${c_reset} %-10s :%s\n" "$nm" "$pt"; fi
  done
  if docker compose -f "$ROOT/docker-compose.yml" ps --status running --services 2>/dev/null | grep -qx vectorizer; then
    printf "    ${c_grn}o${c_reset} %-10s (docker, no port)\n" "vectorizer"
  else
    printf "    ${c_dim}.${c_reset} %-10s (docker, no port)\n" "vectorizer"
  fi
}

cmd_doctor() {
  fail=0
  chk() { # chk <label> <ok:0|1> <hint>
    if [ "$2" -eq 0 ]; then ok "$1"; else warn "$1 — $3"; fail=1; fi
  }
  # chk_run <label> <hint> <cmd...> — run the probe INSIDE an `if`. Running it bare was a
  # silent trap: this script is `set -e`, so the first missing tool killed the whole doctor
  # before its hint ever printed. A new machine got one green line and exit 1 — the opposite
  # of the job. Every probe below must stay wrapped for the same reason.
  chk_run() {
    local label="$1" hint="$2"; shift 2
    if "$@" >/dev/null 2>&1; then chk "$label" 0 ""; else chk "$label" 1 "$hint"; fi
  }
  chk_run "tmux"       "brew install tmux (mac) / your package manager (linux)"        command -v tmux
  chk_run "docker CLI" "install Docker Desktop or OrbStack (mac) / docker (linux)"     command -v docker
  chk_run "docker daemon running" "start Docker Desktop / OrbStack"                    docker info
  chk_run "uv"         "brew install uv, or: curl -LsSf https://astral.sh/uv/install.sh | sh"  command -v uv
  chk_run "pnpm"       "brew install pnpm, or: corepack enable pnpm"                   command -v pnpm
  # e2e/helpers/db.ts seeds and cleans up by shelling out to psql; without it every
  # seeding spec dies with 'spawnSync psql ENOENT' long after doctor said all clear.
  chk_run "psql" "brew install libpq && add /opt/homebrew/opt/libpq/bin to PATH (mac) / pacman -S postgresql-libs, apt install postgresql-client (linux)" command -v psql
  if command -v node >/dev/null 2>&1; then
    nmaj=$(node -e 'console.log(process.versions.node.split(".")[0])' 2>/dev/null || echo 0)
    chk_run "node >= 20 (found $(node --version 2>/dev/null))" "install Node 20+ (brew install node)" \
      test "$nmaj" -ge 20
  else
    chk "node" 1 "install Node 20+ (pnpm needs it)"
  fi
  if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    arch=$(docker info --format '{{.Architecture}}' 2>/dev/null || echo unknown)
    say "  docker arch: $arch (pgvector + pgai worker images are multi-arch: native on Apple silicon and x86)"
  fi
  if command -v doppler >/dev/null 2>&1; then
    if [ -n "$(cd "$ROOT" && doppler configure get project --plain 2>/dev/null)" ]; then
      ok "doppler (secrets from project keptcash)"
    else
      warn "doppler installed but not set up here — run: doppler login && doppler setup --no-interactive"
    fi
  else
    warn "doppler CLI missing — brew install dopplerhq/cli/doppler (mac); secrets fall back to .env"
  fi
  for p in "$DB_PORT postgres(:5433 mapped)" "$API_PORT api" "$WEB_PORT web"; do
    pt="${p%% *}"
    if port_up "$pt" && ! tmux has-session -t "$SESSION" 2>/dev/null; then
      warn "port $pt already in use by something outside this stack — check: lsof -i :$pt"
    fi
  done
  [ -f "$ROOT/.env" ] || warn ".env missing — cp .env.example .env (fine for a first look; needed for creds)"
  # The LLM (backend/app/ai/llm.py) talks to Vertex AI via ADC unless GEMINI_API_KEY is set.
  [ -f "${CLOUDSDK_CONFIG:-$HOME/.config/gcloud}/application_default_credentials.json" ] \
    || warn "no gcloud ADC — run: gcloud auth application-default login (or set GEMINI_API_KEY); drafts/diagnosis fail without it"
  if [ "$fail" -eq 0 ]; then
    ok "environment looks ready: scripts/dev-local.sh install && scripts/dev-local.sh up"
  else
    warn "fix the items above, then re-run doctor"
  fi
  return "$fail"
}

cmd_install() {
  command -v uv >/dev/null 2>&1 || die "uv not found (brew install uv)"
  command -v pnpm >/dev/null 2>&1 || die "pnpm not found (brew install pnpm)"
  info "backend: uv sync";        ( cd "$ROOT/backend"  && uv sync )
  info "frontend: pnpm install";  ( cd "$ROOT/frontend" && pnpm install )
  info "e2e: pnpm install + playwright chromium"
  ( cd "$ROOT/e2e" && pnpm install && pnpm exec playwright install chromium )
  ok "all deps installed"
}

cmd_up() {
  preflight
  ensure_infra
  tmux has-session -t "$SESSION" 2>/dev/null || tmux new-session -d -s "$SESSION" -n _bootstrap -c "$ROOT"
  for s in "${SERVERS[@]}"; do start_window "${s%%|*}" "${s#*|}"; done
  tmux kill-window -t "$SESSION:_bootstrap" 2>/dev/null || true
  echo; ok "Stack starting in tmux session '$SESSION'."; echo
  port_check
  echo
  say "  web http://localhost:$WEB_PORT   api http://localhost:$API_PORT/healthz   db localhost:$DB_PORT"
  say "${c_dim}  Logs:   scripts/dev-local.sh logs api|web|worker|vectorizer${c_reset}"
  say "${c_dim}  Attach: scripts/dev-local.sh attach   (Ctrl-b d to detach)${c_reset}"
  say "${c_dim}  Stop:   scripts/dev-local.sh down${c_reset}"
}

cmd_status() {
  if tmux has-session -t "$SESSION" 2>/dev/null; then
    info "tmux '$SESSION' windows:"
    tmux list-windows -t "$SESSION" -F '    #{window_index}: #{window_name}'
  else warn "session '$SESSION' not running"; fi
  echo; port_check
}

cmd_logs()    { local n="${1:?usage: logs <api|web|worker|vectorizer>}"
  [ "$n" = vectorizer ] && { ( cd "$ROOT" && docker compose logs --tail 200 vectorizer ); return; }
  tmux has-session -t "$SESSION" 2>/dev/null || die "session not running"; tmux capture-pane -p -S -400 -t "$SESSION:$n"; }
cmd_restart() { tmux has-session -t "$SESSION" 2>/dev/null || die "session not running"
  local n="${1:?usage: restart <api|web|worker>}"; tmux kill-window -t "$SESSION:$n" 2>/dev/null || true
  for s in "${SERVERS[@]}"; do [ "${s%%|*}" = "$n" ] && start_window "$n" "${s#*|}" && { ok "restarted $n"; return; }; done
  die "unknown window '$n'"; }
cmd_attach()  { tmux has-session -t "$SESSION" 2>/dev/null || die "not running - start with: scripts/dev-local.sh up"; tmux attach -t "$SESSION"; }
cmd_down() {
  tmux kill-session -t "$SESSION" 2>/dev/null && ok "dev servers stopped" || warn "no session '$SESSION'"
  if [ "${1:-}" = "--all" ]; then
    ( cd "$ROOT" && docker compose down ) && ok "Postgres stopped"
  fi
}
cmd_db_reset() {
  warn "This DESTROYS the local db volume. Migrations re-apply on the next 'up'."
  printf "Type 'reset' to continue: "; read -r ans
  [ "$ans" = "reset" ] || die "aborted"
  ( cd "$ROOT" && docker compose down -v && ${RUN}docker compose up -d )
  ok "fresh db starting; run 'scripts/dev-local.sh up' to apply migrations"
}

# Same command CI runs before e2e. Needs CLERK_SECRET_KEY (doppler / .env) and the db up.
cmd_seed() {
  ( cd "$ROOT/backend" && DATABASE_URL="${DATABASE_URL:-postgresql://app:app@localhost:5433/keptcash}" ${RUN}uv run python -m app.seed_dev )
}

# Connect the dev tenant's QBO + Gmail sandboxes from the Doppler refresh tokens,
# so the live e2e specs run instead of skipping. db-reset drops these; re-run it
# after. Dev only - refuses a production QBO environment.
cmd_connect_sandbox() {
  ( cd "$ROOT/backend" && DATABASE_URL="${DATABASE_URL:-postgresql://app:app@localhost:5433/keptcash}" ${RUN}uv run python -m app.connect_sandbox )
}

case "${1:-up}" in
  doctor)   cmd_doctor ;;
  install)  cmd_install ;;
  up)       cmd_up ;;
  down)     cmd_down "${2:-}" ;;
  status)   cmd_status ;;
  logs)     cmd_logs "${2:-}" ;;
  restart)  cmd_restart "${2:-}" ;;
  attach)   cmd_attach ;;
  db-reset) cmd_db_reset ;;
  seed)     cmd_seed ;;
  connect-sandbox) cmd_connect_sandbox ;;
  -h|--help|help) awk 'NR==1{next} /^#/{sub(/^# ?/,"");print;next}{exit}' "${BASH_SOURCE[0]}" ;;
  *) die "unknown command '$1' (try: doctor|install|up|down|status|logs|restart|attach|db-reset|seed|connect-sandbox)" ;;
esac
