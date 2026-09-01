---
name: dev-local
description: Start, stop, or inspect the local dev stack (Postgres + FastAPI api + Next.js web). Use when asked to "run the app", "start the stack", "dev-local", check logs, or restart a dev server.
---

# dev-local

One command runs everything: `scripts/dev-local.sh up`. Mac + Linux.

| Service | Command (managed by the script) | Port |
|---|---|---|
| postgres | `docker compose up -d db` (pgvector; `up` applies `backend/migrations/*.sql` via the migrator) | 5433 |
| api | `uv run uvicorn app.main:app --reload` in `backend/` | 8000 |
| web | `pnpm dev` in `frontend/` | 3000 |
| worker | `uv run python -m app.worker` in `backend/` | — |

Prerequisites: docker (Desktop/OrbStack on mac), tmux, uv, pnpm, doppler (secrets: `doppler login && doppler setup --no-interactive`, project `keptcash`; servers auto-run through `doppler run`, `.env` is the fallback). New machine: `scripts/dev-local.sh doctor` (checks tools/versions/arch with fix hints), then `scripts/dev-local.sh install`.

Subcommands: `doctor`, `install`, `up`, `down [--all]`, `status`, `logs <api|web>`, `restart <api|web>`, `attach`, `db-reset` (destructive, prompts).

Troubleshooting:
- Port in use → `scripts/dev-local.sh status` shows which; a local Postgres on 5433 or stray `next dev` is the usual cause.
- A window exited → `scripts/dev-local.sh logs <name>` shows why; `restart <name>` after fixing.
- Postgres unhealthy → `docker compose logs db`; `db-reset` for a corrupted volume.
- New migration not applied → re-run `scripts/dev-local.sh up` (the migrator runs pending files in `backend/migrations/` every time, in order).
