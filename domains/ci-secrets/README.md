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
Issue #200 filed 2026-09-10 for backlog item 1, scoped live rather than just restated: confirmed
all 44 GH secret names currently match Doppler `dev` 1:1 (no drift right now), found 3 of the 44
(`DOPPLER_CONFIG`/`_ENVIRONMENT`/`_PROJECT`) referenced nowhere in any workflow, and surfaced an
open question the issue led with — whether `docs/SETUP.md`'s claim of a Doppler-native GitHub
sync integration was real or aspirational, since this domain's own #170 evidence never confirmed
or denied it. **Resolved same day**: the user checked the Doppler dashboard directly — the native
integration is connected. So `docs/SETUP.md` was accurate all along, and the proposed
DOPPLER_TOKEN runtime-pull rewrite would have replaced a working push-based sync with more
complex pull-based machinery for no gain. Closed #200 as not-planned; kept only the zero-risk
part (deleted the 3 dead secrets from GitHub, though Doppler auto-computes and will likely
re-add them on the next sync — they're harmless, not real secrets). The #170 incident's one-time
7.5h lag stays unexplained but low-priority: the preflight guard already makes any recurrence one
loud failure, not four confusing ones.

## Backlog
- [x] #200 — investigated whether to replace the 44 hand-mirrored secrets with a DOPPLER_TOKEN
      runtime-pull. Closed not-planned: the Doppler-native GitHub sync is confirmed connected
      (dashboard-checked), so `docs/SETUP.md` was right and the rewrite was unnecessary
      complexity. Only kept the zero-risk find (3 dead secrets, `DOPPLER_CONFIG`/`_ENVIRONMENT`/
      `_PROJECT`, deleted from GitHub — Doppler auto-computes these, may reappear on next sync,
      harmless either way).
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
The secrets were not rotated mid-window; they were absent, then bulk-(re)created. At the time,
no `gh secret set` call was found anywhere in this repo's own code, which read as "no sync
exists" — corrected 2026-09-10: the Doppler-native GitHub integration is in fact connected
(dashboard-confirmed), so that bulk push was almost certainly that integration firing, not a
hand-run script. Why it took ~7.5h to fire that one time is still unexplained.

## Metrics
`metrics/` — TBD. Candidate: count of CI runs red for a missing-credential cause per week.

## Timeline
2026-09-09 | test run (issue #170) — confirmed the bulk-repush timestamps, shipped the e2e preflight guard in ci.yml; Doppler->GH sync still manual (backlog).
2026-09-10 | scoping — investigated backlog item 1 live before filing: `doppler secrets` vs
`gh secret list` diff is currently clean (44=44), grepped `.github/workflows/*.yml` for actual
secret usage per job (only `evals`/`e2e`/`acceptance` consume any), and found `docs/SETUP.md`
asserts a Doppler-native GitHub sync integration this domain's own prior evidence never
confirmed or denied. Filed #200 with that open question as the implementer's first step, plus
the concrete per-job/gate-refactor scope if the runtime-pull rewrite is the way forward.
2026-09-10 | resolved — user checked the Doppler dashboard directly: the native GitHub
integration is connected. Closed #200 not-planned (rewrite unneeded, docs were accurate),
deleted the 3 dead `DOPPLER_*` secrets from GitHub as the only real leftover action, corrected
this README's prior "no sync exists" conclusion.
