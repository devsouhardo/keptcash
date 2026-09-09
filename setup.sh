#!/usr/bin/env bash
# Boots the whole Keptcash stack: docker -> db + vectorizer -> deps -> migrate
# (+ seed) -> api + worker + web. Mirrors scripts/dev-local.sh, minus tmux.
#
# Dual-use:
#   - on a Daytona box: `bash cbx.sh up <name>` runs this and waits for STACK READY.
#   - locally:          `bash setup.sh` — idempotent, skips whatever is already up.
# Secrets arrive as plain env (forwarded by crabbox per .crabbox.yaml `env.allow`,
# or `doppler run -- bash setup.sh` locally). Nothing here reads .env.
set -euo pipefail
cd "$(dirname "$0")"

# `bash setup.sh down`: stop the servers this script started and the compose
# services (data volume kept). Used by cbx.sh down on a static SSH box, where
# nothing else reaps them.
if [ "${1:-}" = "down" ]; then
  export DB_PORT="${DB_PORT:-5433}"
  # By command line, not just by port: `next dev` and uvicorn re-spawn a
  # listener when only the child holding the socket is killed.
  pkill -u "$(id -un)" -f "[n]ext dev -H 127.0.0.1 -p ${WEB_PORT:-3000}" 2>/dev/null || true
  pkill -u "$(id -un)" -f "[u]vicorn app.main:app --host 127.0.0.1 --port ${API_PORT:-8000}" 2>/dev/null || true
  pkill -u "$(id -un)" -f "[p]ython -m app.worker" 2>/dev/null || true
  for port in "${API_PORT:-8000}" "${WEB_PORT:-3000}"; do
    for _ in $(seq 1 10); do
      pids="$(lsof -ti tcp:"$port" -sTCP:LISTEN 2>/dev/null || true)"
      [ -z "$pids" ] && break
      kill $pids 2>/dev/null || true; sleep 1
    done
  done
  docker compose down >/dev/null 2>&1 || true
  echo "STACK DOWN"; exit 0
fi

# Ports default to dev-local's; a shared box (the tuiber VPS, where Dokploy owns
# 3000) sets WEB_PORT/API_PORT/DB_PORT and everything below follows.
export DB_PORT="${DB_PORT:-5433}"
API_PORT="${API_PORT:-8000}"
WEB_PORT="${WEB_PORT:-3000}"
DB_URL="${DATABASE_URL:-postgresql://app:app@localhost:${DB_PORT}/keptcash}"
# Per-user so a shared box (the tuiber VPS) never has one account's stale,
# unwritable /tmp/*.log block another account's run.
LOG_DIR="${LOG_DIR:-/tmp/keptcash-$(id -un)}"; mkdir -p "$LOG_DIR"
WEB_URL="http://localhost:${WEB_PORT}"
API_URL="http://localhost:${API_PORT}"
# The api verifies the Clerk token's azp against this list; the web origin here must be on it.
case ",${CLERK_AUTHORIZED_PARTIES:-}," in *",${WEB_URL},"*) ;; *) export CLERK_AUTHORIZED_PARTIES="${CLERK_AUTHORIZED_PARTIES:+${CLERK_AUTHORIZED_PARTIES},}${WEB_URL}" ;; esac

_T0=$(date +%s); _TL=$_T0
phase() { local now; now=$(date +%s); echo "[t] +$((now-_TL))s (total $((now-_T0))s) — $*"; _TL=$now; }
up() { curl -sf "http://127.0.0.1:$1" >/dev/null 2>&1; }
wait_for() { for _ in $(seq 1 90); do up "$1" && return 0; sleep 2; done; return 1; }

# ── docker (no-op locally; docker-in-docker on the box) ─────────────────────
if docker info >/dev/null 2>&1; then
  echo "[setup] docker already up"
elif [ -S /var/run/docker.sock ]; then
  # A daemon exists (a shared host running production): never start a second
  # one; the fix is group membership, not sudo dockerd.
  echo "[setup] dockerd failed: /var/run/docker.sock exists but is not accessible — add this user to the docker group"; exit 1
else
  echo "[setup] starting docker daemon…"
  sudo dockerd >"$LOG_DIR"/dockerd.log 2>&1 &
  for _ in $(seq 1 40); do docker info >/dev/null 2>&1 && break; sleep 1; done
  docker info >/dev/null 2>&1 || { echo "[setup] dockerd failed"; tail -30 "$LOG_DIR"/dockerd.log; exit 1; }
  sudo chmod 666 /var/run/docker.sock 2>/dev/null || true
fi
phase "docker up"

# ── services: Postgres + pgai vectorizer, same compose file as dev-local ────
docker compose up -d || { echo "[setup] services failed"; exit 1; }
for _ in $(seq 1 60); do docker compose exec -T db pg_isready -U app -d keptcash >/dev/null 2>&1 && break; sleep 1; done
docker compose exec -T db pg_isready -U app -d keptcash >/dev/null 2>&1 \
  || { echo "[setup] services failed: postgres not healthy"; docker compose logs db | tail -20; exit 1; }
phase "services up"

# ── deps ────────────────────────────────────────────────────────────────────
( cd backend && uv sync )
( cd frontend && pnpm install --frozen-lockfile )
( cd e2e && pnpm install --frozen-lockfile )
phase "install"

# ── migrate (+ seed the Clerk dev org when its creds are present; idempotent) ─
( cd backend && DATABASE_URL="$DB_URL" uv run python -m app.migrate )
if [ -n "${CLERK_SECRET_KEY:-}" ] && [ -n "${SEED_ADMIN_PASSWORD:-}" ]; then
  ( cd backend && DATABASE_URL="$DB_URL" uv run python -m app.seed_dev )
  # A fresh box has no QBO/Gmail connections; replay the e2e refresh tokens so
  # the live specs run instead of skipping (dev-local.sh connect-sandbox does the same).
  if [ -n "${E2E_QBO_REFRESH_TOKEN:-}" ] && [ -n "${E2E_GMAIL_TEST_REFRESH_TOKEN:-}" ]; then
    ( cd backend && DATABASE_URL="$DB_URL" uv run python -m app.connect_sandbox ) || echo "[setup] connect-sandbox failed (live specs will skip)"
  fi
else
  echo "[setup] seed skipped (CLERK_SECRET_KEY / SEED_ADMIN_PASSWORD not set)"
fi
phase "migrate"

# ── servers (skip each one that already answers) ────────────────────────────
if up "$API_PORT/healthz"; then
  echo "[setup] api already up"
else
  echo "[setup] starting api + worker…"
  ( cd backend && DATABASE_URL="$DB_URL" nohup uv run uvicorn app.main:app --host 127.0.0.1 --port "$API_PORT" >"$LOG_DIR"/api.log 2>&1 & )
  ( cd backend && DATABASE_URL="$DB_URL" nohup uv run python -m app.worker >"$LOG_DIR"/worker.log 2>&1 & )
  wait_for "$API_PORT/healthz" || { echo "[setup] dev server not up: api"; tail -20 "$LOG_DIR"/api.log; exit 1; }
fi
if up "$WEB_PORT"; then
  echo "[setup] web already up"
else
  echo "[setup] starting web…"
  ( cd frontend && API_URL="$API_URL" nohup pnpm exec next dev -H 127.0.0.1 -p "$WEB_PORT" >"$LOG_DIR"/web.log 2>&1 & )
  wait_for "$WEB_PORT" || { echo "[setup] dev server not up: web"; tail -20 "$LOG_DIR"/web.log; exit 1; }
fi
phase "servers up"

echo "STACK READY"
exit 0
