# crabbox + Daytona snapshot image for Keptcash — bakes the SLOW, STATIC tools only.
# App code is NOT copied: crabbox rsyncs the working tree at run time, so the
# build context is just devbox/.
#
# Build (once, after `daytona login`):
#   daytona snapshot create keptcash-test --dockerfile devbox/Dockerfile --context devbox \
#     --cpu 4 --memory 8 --disk 10
# .crabbox.yaml points at it (daytona.snapshot). Rebuild when a pin below changes.
FROM node:22-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl gnupg git jq lsof procps sudo iptables postgresql-client \
 && rm -rf /var/lib/apt/lists/*

# docker-in-docker for docker-compose.yml (Postgres+pgvector, pgai vectorizer).
# Pinned to 27.0.3: docker 28+ defaults to the containerd snapshotter, which
# Daytona's kernel rejects ("overlay mount ... no such file or directory").
ARG DOCKER_VERSION=27.0.3
ARG COMPOSE_VERSION=v2.32.4
RUN curl -fsSL "https://download.docker.com/linux/static/stable/x86_64/docker-${DOCKER_VERSION}.tgz" -o /tmp/docker.tgz \
 && tar -xzf /tmp/docker.tgz -C /usr/local/bin --strip-components=1 \
 && rm /tmp/docker.tgz \
 && mkdir -p /usr/local/lib/docker/cli-plugins \
 && curl -fsSL "https://github.com/docker/compose/releases/download/${COMPOSE_VERSION}/docker-compose-linux-x86_64" \
      -o /usr/local/lib/docker/cli-plugins/docker-compose \
 && chmod +x /usr/local/lib/docker/cli-plugins/docker-compose \
 && dockerd --version && docker compose version
# the (non-root) sandbox user starts dockerd without a password (setup.sh)
RUN echo 'ALL ALL=(root) NOPASSWD: /usr/local/bin/dockerd, /usr/bin/chmod' > /etc/sudoers.d/dockerd \
 && chmod 0440 /etc/sudoers.d/dockerd

# uv + Python 3.12 (backend). Shared install dir so any sandbox user finds it.
ENV UV_PYTHON_INSTALL_DIR=/opt/uv/python UV_LINK_MODE=copy
RUN curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh \
 && uv python install 3.12 && chmod -R a+rX /opt/uv

# pnpm pinned to frontend/e2e `packageManager`.
RUN corepack enable && corepack prepare pnpm@10.33.0 --activate

# Browsers: chromium for the e2e suite (@playwright/test in e2e/pnpm-lock.yaml —
# keep PLAYWRIGHT_VERSION equal to it), Chrome for playwright-cli (the in-box
# driver cbx.sh uses), ffmpeg for its video recording. Shared path so the
# browsers resolve for any user.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
ARG PLAYWRIGHT_VERSION=1.62.1
ARG PLAYWRIGHT_CLI_VERSION=0.1.19
RUN npx --yes playwright@${PLAYWRIGHT_VERSION} install --with-deps chromium chrome \
 && npm install -g @playwright/cli@${PLAYWRIGHT_CLI_VERSION} \
 && node "$(npm root -g)/@playwright/cli/node_modules/playwright-core/cli.js" install ffmpeg \
 && chmod -R a+rX /opt/ms-playwright \
 && playwright-cli --version
