---
name: dev-local
description: Start, stop, or inspect the local dev stack (Postgres + pgai vectorizer + FastAPI api + Next.js web). Use when asked to "run the app", "start the stack", "dev-local", check logs, or restart a dev server.
---

# dev-local

One command runs everything: `scripts/dev-local.sh up`. Mac + Linux.

| Service | Command (managed by the script) | Port |
|---|---|---|
| postgres | `docker compose up -d` (pgvector; `up` applies `backend/migrations/*.sql` via the migrator) | 5433 |
| vectorizer | `docker compose up -d` (`timescale/pgai-vectorizer-worker`, chunks + embeds `documents` into `document_chunks`; needs `OPENAI_API_KEY`, embeddings are the one OpenAI call) | — |
| api | `uv run uvicorn app.main:app --reload` in `backend/` | 8000 |
| web | `pnpm dev` in `frontend/` | 3000 |
| worker | `uv run python -m app.worker` in `backend/` | — |

Prerequisites: docker (Desktop/OrbStack on mac), tmux, uv, pnpm, doppler (secrets: `doppler login && doppler setup --no-interactive`, project `keptcash`; servers auto-run through `doppler run`, `.env` is the fallback), gcloud ADC for the LLM (`gcloud auth application-default login`, or `GEMINI_API_KEY`). New machine: `scripts/dev-local.sh doctor` (checks tools/versions/arch/ADC with fix hints), then `scripts/dev-local.sh install`, then after the first `up`: `scripts/dev-local.sh seed` (Clerk dev org + the `*@dev.example.com` users that e2e and `/verify` log in as; idempotent, CI runs the same).

Subcommands: `doctor`, `install`, `up`, `down [--all]`, `status`, `logs <api|web|worker|vectorizer>`, `restart <api|web|worker>`, `attach`, `seed`, `db-reset` (destructive, prompts; re-`seed` after).

Troubleshooting:
- Port in use → `scripts/dev-local.sh status` shows which; a local Postgres on 5433 or stray `next dev` is the usual cause.
- A window exited → `scripts/dev-local.sh logs <name>` shows why; `restart <name>` after fixing.
- Postgres unhealthy → `docker compose logs db`; `db-reset` for a corrupted volume.
- New migration not applied → re-run `scripts/dev-local.sh up` (the migrator runs pending files in `backend/migrations/` every time, in order).
- e2e login fails / `authedContext` can't find a user → `scripts/dev-local.sh seed` (fresh db, or after `db-reset`).
- Drafts/diagnosis 500 with a credentials error → no ADC; `doctor` shows the fix.
- Documents never get chunks → `scripts/dev-local.sh logs vectorizer`; `ApiKeyNotFoundError` means `OPENAI_API_KEY` is empty in doppler/.env (restart with `up` after setting it). `select * from ai.vectorizer_status` shows `pending_items`.
