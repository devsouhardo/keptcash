#!/usr/bin/env bash
# One-time tool install on a static SSH box (the tuiber VPS) so setup.sh can
# boot the stack there: node + pnpm, uv + Python 3.12, psql, Playwright's
# Chromium (the e2e suite) and Chrome + playwright-cli (cbx.sh pw). Idempotent.
# Run from the Mac: `ssh crabbox 'bash -s' < devbox/vps-bootstrap.sh`.
# Pins match devbox/Dockerfile (the Daytona snapshot) so the two never drift.
#
# Runs as the `crabbox` runner account, which has NO sudo and already carries
# node/pnpm/python/playwright-cli via mise and its own rootless docker: there,
# every sudo step below is skipped and only the uv install actually does work.
set -euo pipefail
# No-sudo accounts skip the apt/npm -g steps rather than aborting the script.
sudo() { command sudo -n "$@" 2>/dev/null || echo "[bootstrap] skipped (no sudo): $*" >&2; }
PNPM_VERSION=10.33.0
PLAYWRIGHT_VERSION=1.62.1        # = @playwright/test in e2e/pnpm-lock.yaml
PLAYWRIGHT_CLI_VERSION=0.1.19

export DEBIAN_FRONTEND=noninteractive
sudo apt-get update -qq
sudo apt-get install -y -qq --no-install-recommends ca-certificates curl git jq lsof procps postgresql-client tmux nodejs npm >/dev/null
echo "node $(node --version) npm $(npm --version)"

command -v corepack >/dev/null || sudo npm install -g corepack >/dev/null
sudo corepack enable
corepack prepare "pnpm@${PNPM_VERSION}" --activate
echo "pnpm $(pnpm --version)"

if ! command -v uv >/dev/null; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$HOME/.local/bin" sh >/dev/null
fi
export PATH="$HOME/.local/bin:$PATH"
uv python install 3.12 >/dev/null
echo "uv $(uv --version)"

# Browsers in the user's cache (shared by every lease's e2e/node_modules).
# --with-deps needs root; without it, install the browsers only (the system libs
# are already on this box from the sudo-capable run).
npx --yes "playwright@${PLAYWRIGHT_VERSION}" install --with-deps chromium chrome >/dev/null 2>&1 \
  || npx --yes "playwright@${PLAYWRIGHT_VERSION}" install chromium chrome >/dev/null
sudo npm install -g "@playwright/cli@${PLAYWRIGHT_CLI_VERSION}" >/dev/null
node "$(npm root -g)/@playwright/cli/node_modules/playwright-core/cli.js" install ffmpeg >/dev/null 2>&1 || true
echo "playwright-cli $(playwright-cli --version)"

# The host docker daemon runs production (Dokploy); the stack's compose project
# is its own, on its own ports (setup.sh WEB_PORT/API_PORT/DB_PORT). The lease
# user talks to that daemon (docker group; new SSH sessions pick it up), and
# setup.sh refuses to start a second daemon next to it.
# The crabbox account instead runs its own rootless daemon (DOCKER_HOST in its
# .bashrc), so it is already fine and needs no group change.
docker info >/dev/null 2>&1 && echo "docker ok ($USER)" \
  || { id -nG | grep -qw docker || sudo usermod -aG docker "$USER"; }
echo "VPS BOOTSTRAP DONE"
