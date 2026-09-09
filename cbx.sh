#!/usr/bin/env bash
# cbx.sh — front door to an isolated Keptcash box (via crabbox). Each box runs
# the full stack from setup.sh, so agents never share a db or a port. Secrets
# are forwarded from THIS shell (.crabbox.yaml env.allow): run every verb as
# `doppler run -- bash cbx.sh …`.
#
# Providers (.crabbox.yaml): default `ssh` = the tuiber VPS (one lease per
# host, full egress, sits next to production Dokploy so the stack uses ports
# 3100/8100/5533); `CBX_PROVIDER=daytona` = a fresh Daytona sandbox.
#
#   bash cbx.sh up     <name>            # lease a box, run setup.sh → STACK READY
#   bash cbx.sh e2e    <name> [args]     # run the Playwright suite on the box
#   bash cbx.sh logs   <name>            # tail the setup log
#   bash cbx.sh tunnel <name> &          # localhost:3000/8000 → the box's stack
#   bash cbx.sh pw     <name> -- <args>  # playwright-cli IN the box
#   bash cbx.sh get    <name> <remote> <local>   # pull a screenshot/video off the box
#   bash cbx.sh down   <name>            # stop the stack + release (no auto-stop anywhere)
set -euo pipefail

PROVIDER="${CBX_PROVIDER:-ssh}"
READY_MARKER="STACK READY"
if [ "$PROVIDER" = ssh ]; then
  WEB_PORT=3100; API_PORT=8100; DB_PORT=5533   # 3000 is Dokploy's on the VPS
else
  WEB_PORT=3000; API_PORT=8000; DB_PORT=5433
fi
PORTS="WEB_PORT=$WEB_PORT API_PORT=$API_PORT DB_PORT=$DB_PORT"
TUNNEL_PORTS="3000:localhost:$WEB_PORT 8000:localhost:$API_PORT"
# Expanded ON THE BOX (single-quoted here): matches setup.sh's LOG_DIR, so a
# shared box keeps one account's logs out of another's way.
RLOGDIR='/tmp/keptcash-$(id -un)'; RLOG="$RLOGDIR/setup.log"

# No-doppler fallback only: under `doppler run` the .env template (empty values)
# must not clobber the real secrets.
[ -z "${DOPPLER_PROJECT:-}" ] && [ -f .env ] && { set -a; . ./.env; set +a; }
# Machine-local provider credentials (DAYTONA_API_KEY) when they are not in Doppler.
[ -f "$HOME/.config/crabbox/env" ] && { set -a; . "$HOME/.config/crabbox/env"; set +a; }

CMD="${1:-}"; NAME="${2:-demo}"
IDFILE=".cbx-${NAME}.id"
resolve_id() { [ -s "$IDFILE" ] && cat "$IDFILE" || { echo "✗ no box for '$NAME' (run: bash cbx.sh up $NAME)" >&2; exit 1; }; }
R()  { crabbox run --provider "$PROVIDER" --id "$1" "${@:2}"; }
RN() { crabbox run --provider "$PROVIDER" --id "$1" --no-sync "${@:2}"; }

case "$CMD" in
up)
  # Re-runnable: an existing live lease is reused and setup.sh (idempotent) re-applied.
  if [ -s "$IDFILE" ] && RN "$(cat "$IDFILE")" -- true >/dev/null 2>&1; then
    ID="$(cat "$IDFILE")"; echo "▸ reusing box $ID"
  else
    echo "▸ leasing box ($PROVIDER)…"
    out="$(crabbox warmup --provider "$PROVIDER" --slug "$NAME" 2>&1)"; echo "$out"
    ID="$(echo "$out" | grep -oE 'leased +[A-Za-z0-9_.-]+' | head -1 | awk '{print $2}')"
    [ -n "$ID" ] || { echo "✗ could not parse lease id"; exit 1; }
    echo "$ID" > "$IDFILE"; echo "  (lease $ID)"
  fi

  echo "▸ waiting for the box…"
  for _ in $(seq 1 30); do RN "$ID" -- true >/dev/null 2>&1 && break; sleep 3; done

  # setup.sh is backgrounded and polled with --no-sync: Daytona caps an exec at
  # 60s, and a plain `run` re-syncs the tree, which would corrupt the install in flight.
  echo "▸ starting setup.sh on the box (ports web $WEB_PORT api $API_PORT db $DB_PORT)…"
  R "$ID" -- bash -lc "unset NODE_OPTIONS; mkdir -p $RLOGDIR; $PORTS setsid bash setup.sh >$RLOG 2>&1 </dev/null & echo started" >/dev/null
  echo "▸ waiting for ${READY_MARKER} (first run pulls images — a few min)…"
  for _ in $(seq 1 90); do
    RN "$ID" -- bash -lc "grep -q '${READY_MARKER}' $RLOG" >/dev/null 2>&1 \
      && { echo "✓ ${READY_MARKER} — app on the box at localhost:${WEB_PORT}"; exit 0; }
    RN "$ID" -- bash -lc "grep -qiE 'dockerd failed|services failed|dev server not up' $RLOG" >/dev/null 2>&1 \
      && { echo "✗ setup failed:"; RN "$ID" -- bash -lc "tail -15 $RLOG"; exit 1; }
    sleep 10
  done
  echo "✗ timed out:"; RN "$ID" -- bash -lc "tail -15 $RLOG"; exit 1
  ;;

e2e)    ID="$(resolve_id)"; shift 2 || true
        RN "$ID" -- bash -lc "cd e2e && WEB_URL=http://localhost:$WEB_PORT API_URL=http://localhost:$API_PORT E2E_DATABASE_URL=postgresql://app:app@localhost:$DB_PORT/keptcash pnpm test $*" ;;

logs)   RN "$(resolve_id)" -- bash -lc "tail -40 $RLOG" ;;

tunnel)
  ID="$(resolve_id)"
  SSH="$(crabbox ssh --provider "$PROVIDER" --id "$ID" --show-secret 2>/dev/null | tail -1)"
  [ -n "$SSH" ] || { echo "✗ no ssh command for $ID"; exit 1; }
  L=""; for p in $TUNNEL_PORTS; do L="$L -L $p"; done
  echo "▸ tunneling$L  (Ctrl-C to stop) → open http://localhost:3000"
  eval "$SSH -N$L"
  ;;

pw)     ID="$(resolve_id)"; shift 2 || true; [ "${1:-}" = "--" ] && shift || true
        RN "$ID" -- playwright-cli "$@" ;;

get)    ID="$(resolve_id)"; REMOTE="${3:?usage: get <name> <remote> <local>}"; LOCAL="${4:?usage: get <name> <remote> <local>}"
        RN "$ID" -- bash -lc "base64 -w0 '$REMOTE'" 2>/dev/null | sed -n '/^[A-Za-z0-9+/=]\{16,\}$/p' | base64 -d > "$LOCAL"
        echo "✓ pulled $REMOTE → $LOCAL ($(wc -c < "$LOCAL") bytes)" ;;

down)   ID="$(resolve_id)"
        # A static host reaps nothing on release: stop the servers + compose first.
        [ "$PROVIDER" = ssh ] && RN "$ID" -- bash -lc "$PORTS bash setup.sh down" 2>/dev/null | grep -E "STACK DOWN" || true
        crabbox stop --provider "$PROVIDER" "$ID" 2>&1 | tail -1; rm -f "$IDFILE" ".cbx-${NAME}.sandbox" ;;

*)      echo "usage: bash cbx.sh {up|e2e|logs|tunnel|pw|get|down} <name>"; exit 1 ;;
esac
