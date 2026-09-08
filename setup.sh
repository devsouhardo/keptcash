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

DB_URL="${DATABASE_URL:-postgresql://app:app@localhost:5433/keptcash}"
API_PORT=8000
WEB_PORT=3000

_T0=$(date +%s); _TL=$_T0
phase() { local now; now=$(date +%s); echo "[t] +$((now-_TL))s (total $((now-_T0))s) — $*"; _TL=$now; }
up() { curl -sf "http://127.0.0.1:$1" >/dev/null 2>&1; }
wait_for() { for _ in $(seq 1 90); do up "$1" && return 0; sleep 2; done; return 1; }

# ── docker (no-op locally; docker-in-docker on the box) ─────────────────────
if docker info >/dev/null 2>&1; then
  echo "[setup] docker already up"
else
  echo "[setup] starting docker daemon…"
  sudo dockerd >/tmp/dockerd.log 2>&1 &
  for _ in $(seq 1 40); do docker info >/dev/null 2>&1 && break; sleep 1; done
  docker info >/dev/null 2>&1 || { echo "[setup] dockerd failed"; tail -30 /tmp/dockerd.log; exit 1; }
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
  ( cd backend && DATABASE_URL="$DB_URL" nohup uv run uvicorn app.main:app --port "$API_PORT" >/tmp/api.log 2>&1 & )
  ( cd backend && DATABASE_URL="$DB_URL" nohup uv run python -m app.worker >/tmp/worker.log 2>&1 & )
  wait_for "$API_PORT/healthz" || { echo "[setup] dev server not up: api"; tail -20 /tmp/api.log; exit 1; }
fi
if up "$WEB_PORT"; then
  echo "[setup] web already up"
else
  echo "[setup] starting web…"
  ( cd frontend && nohup pnpm dev >/tmp/web.log 2>&1 & )
  wait_for "$WEB_PORT" || { echo "[setup] dev server not up: web"; tail -20 /tmp/web.log; exit 1; }
fi
phase "servers up"

echo "STACK READY"
