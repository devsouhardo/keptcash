---
kind: domain
domain: ci-secrets
status: active
goal: CI never goes red for a missing credential — every required secret is present, sourced from Doppler, and its absence fails loudly in one step
cadence: manual (on a red CI run whose cause smells like a credential)
---

# ci-secrets — the credential supply chain into CI

This loop owns the path from Doppler project `keptcash` to GitHub Actions
secrets to the runner env. It consumes red CI runs and the e2e suite's 5xx/"required" errors; it
produces hardening in .github/workflows/* plus signals when a credential silently disappears.

## Current focus
Issue #170 — QBO_CLIENT_ID/QBO_CLIENT_SECRET absent from the runner for ~7.5h (runs #252-256),
cascading into 4 unrelated red tests. Preflight guard shipped; the Doppler->GH sync is still manual.

## Backlog
- [ ] Replace the 44 hand-mirrored GH Actions secrets with a single DOPPLER_TOKEN + `doppler secrets download --no-file --format env >> $GITHUB_ENV` step (removes the whole class of drift this loop exists for)
- [ ] Extend the preflight guard to .github/workflows/acceptance.yml (same failure mode, unguarded)
- [ ] Decide the source of truth for `stg`: keptcash/stg has no QBO_CLIENT_ID while dev and prd do
- [ ] Reconcile .env.example with keptcash/dev — 22 live keys are undocumented (NYLAS_*, R2_*, E2E_*, MFA_GRACE_DAYS, SEED_ADMIN_PASSWORD) and 2 documented keys are absent from Doppler (CLERK_JWKS_CACHE_TTL_SECONDS, GOOGLE_SERVICE_ACCOUNT_JSON)

## Evidence & analysis
Issue #170, filed by [[e2e-ci-watch]] (bucket B) — that loop triages the `e2e` job's logs; this
one owns the credential path underneath it.

Root cause confirmed by GitHub's own secret timestamps: 43 of the 44 repo secrets carry
updatedAt 2026-09-09T02:55:53-55Z (10 + 19 + 14 across three consecutive seconds — one bulk
script push), landing between run #256 (02:49Z, red) and #257 (03:07Z, QBO calls healthy again);
the 44th, E2E_QBO_REFRESH_TOKEN, was pushed separately later at 03:46:37Z.
The secrets were not rotated mid-window; they were absent, then bulk-(re)created. No
Doppler->GH sync exists in this repo (no `gh secret set` anywhere), so the mirror is hand-run and
can silently drift again.

## Metrics
`metrics/` — TBD. Candidate: count of CI runs red for a missing-credential cause per week.

## Timeline
2026-09-09 | test run (issue #170) — confirmed the bulk-repush timestamps, shipped the e2e preflight guard in ci.yml; Doppler->GH sync still manual (backlog).
