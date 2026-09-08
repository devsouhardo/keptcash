# Deploy: Dokploy on the tuiber box

Planning pack §7.1: one VPS runs everything, docker compose, Traefik in front.
The stack is `deploy/docker-compose.yml`; the images are `backend/Dockerfile`
(api, worker, migrator — one image, three commands) and `frontend/Dockerfile`
(Next.js standalone). Public URL: `https://keptcash.tuiber.com` (already
resolves to the box).

## Shape

- One public host. The browser talks to `/api/*` on the same origin and Next
  proxies it to the `api` service (`next.config.ts` rewrites), so there is no
  CORS and no second domain. Server components call the API directly over the
  compose network.
- OAuth callbacks and the Clerk webhook therefore live under `/api/…` on the
  public host, e.g. `https://keptcash.tuiber.com/api/integrations/qbo/callback`.
  The Clerk middleware skips `/api/`; FastAPI does its own bearer and signature
  checks there.
- `migrate` runs once per deploy before `api` and `worker` start.
- Secrets come from Doppler through Dokploy's Doppler integration; the compose
  file reads every value as `${VAR}` and only maps the ones each service needs.

## Dokploy setup (once)

1. Project → **Compose** application, source = this GitHub repo, branch `main`,
   compose path `deploy/docker-compose.yml`.
2. Environment → **Doppler**: project `keptcash`, config `prd` (or `stg`).
   Because `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` is a build arg, it must be
   visible at build time; if the build cannot see it, add it under the
   application's build args as well.
3. Domains → host `keptcash.tuiber.com`, service `web`, port `3000`, HTTPS on.
4. Deploy. Watch `migrate` finish, then `api` become healthy, then `web`.

**Environment is a snapshot of references.** Dokploy's Environment tab holds
explicit `VAR=${{vault.keptcash.VAR}}` lines (from "Import secrets from vault").
A key added to Doppler later is *not* picked up until its line is added there
too (import again, or paste the line) **and** the app is redeployed; values are
resolved at deploy time, so a Doppler value change also needs a redeploy. The
compose file's `${VAR:-}` defaults make a forgotten line look like "not
configured" in the app rather than a failed deploy. The reverse also bites:
a line whose secret was **deleted** from Doppler aborts the whole deploy
(`Doppler: secret "X" not found in this config`) and the previous containers
keep running, so remove the line from the tab whenever a key leaves Doppler.

## Doppler config the stack needs

Required (`:?` in the compose file): `POSTGRES_PASSWORD`, `CLERK_SECRET_KEY`,
`CLERK_FRONTEND_API_URL`, `CLERK_AUTHORIZED_PARTIES` (`https://keptcash.tuiber.com`),
`APP_ENCRYPTION_KEY`, `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY`.

Per-environment URLs: `QBO_REDIRECT_URI`, `GMAIL_REDIRECT_URI`,
`NYLAS_REDIRECT_URI` = `https://keptcash.tuiber.com/api/integrations/<qbo|gmail|nylas>/callback`,
registered verbatim with Intuit, Google and Nylas. `CLERK_WEBHOOK_SECRET` from a
Clerk endpoint pointing at `https://keptcash.tuiber.com/api/webhooks/clerk`.

LLM: the VPS has no GCP identity and the org forbids service-account keys, so
set `GEMINI_API_KEY` (a Google Cloud API key restricted to the Generative
Language API) — `backend/app/ai/llm.py` routes to the Gemini API when it is
present, and the vectorizer + `retrieve.py` embed with it too. Everything
else in `docs/SETUP.md` applies unchanged.

## Local check of the exact production images

```
doppler run -- docker compose -p keptcash-prod -f deploy/docker-compose.yml build
POSTGRES_PASSWORD=app doppler run -- docker compose -p keptcash-prod -f deploy/docker-compose.yml up -d
docker compose -p keptcash-prod -f deploy/docker-compose.yml ps     # migrate exited 0, api healthy
docker compose -p keptcash-prod -f deploy/docker-compose.yml down -v
```

The stack publishes no host ports (Traefik reaches it on the Dokploy network),
so probe from inside: `docker compose … exec web wget -qO- http://api:8000/healthz`.
