---
kind: domain
domain: sandbox-grants
status: active
goal: the e2e dev tenant's live OAuth grants (QuickBooks, Gmail, Nylas) never silently expire — every grant's remaining life is known before CI goes red
cadence: manual, expiry-driven (Intuit refresh tokens carry ~100 days; re-check monthly)
---

# sandbox-grants — OAuth grant expiry watch

Exchanges each provider's refresh token against the live OAuth server (Intuit, Google) to
measure how much life the grant has left. Consumes the grants themselves plus the live-sandbox
specs that go red or self-skip when one lapses; produces a re-minted token and its Doppler/GH
secret update, or a signal.

**Boundary vs neighbours.** [[e2e-ci-watch]] triages the `e2e` job's logs — it sees the symptom
(a red or skipped spec). [[ci-secrets]] owns whether a secret *value* reaches the runner at all
(presence, drift). This loop owns whether the *grant behind that value* is still honoured by the
provider. Different failure mode (the provider says no), different fix (a human OAuth consent
round trip), different cadence (expiry-driven, not log-driven).

## Current focus

Issue #201 (2026-09-10) found the real version of what #171 only suspected: `E2E_QBO_REFRESH_TOKEN`
in Doppler genuinely went `invalid_grant`. Root cause is structural, not a one-off — the static
Doppler secret (CI's bootstrap path) and the dev tenant's own DB-stored token (rotated by real
live-app usage) are two independent consumers of the same underlying Intuit grant chain; nothing
keeps them in sync, so either one rotating silently kills the other's copy. Fixed *without* a new
OAuth consent round trip: pulled the currently-valid token straight out of the live app's own
connection and pushed that to Doppler. The desync itself is still possible to hit again — see
backlog.

## Backlog

- [ ] Nothing keeps CI's static `E2E_QBO_REFRESH_TOKEN` and the live app's own rotating token in sync — either have a successful CI run write its rotated token back to Doppler, or accept this as periodic manual maintenance caught by `--check` (issue #201)
- [ ] Nothing runs `--check` on a schedule, so the next lapse is still discovered by a red CI run — a monthly cron (or a nightly step that only warns) is the missing half
- [ ] `--check` covers no Nylas grant because the dev tenant has none at all; `nylas-loop.spec.ts` has skipped in every run — issue #174
- [ ] Google reports no refresh-token expiry, so Gmail's `--check` proves liveness but yields no countdown; find out whether that grant is in testing mode (7-day) or published — issue #175
- [ ] Decide whether an expired grant should hard-fail `ci.yml`'s e2e job. Today `connect_sandbox` failure is swallowed by `|| echo "::warning::"`, but `services.spec.ts:77` already fails on the same condition, so the guard may be redundant
- [ ] Integrations UI's Gmail card shows `ERROR` sync health even though `--check` reports the Gmail grant live — likely the same stale-DB-row-vs-live-grant mismatch QBO just had, unconfirmed (found while investigating #201)
- [ ] Intuit's app config has no `http://localhost:8000/integrations/qbo/callback` registered as a redirect URI — a *real* new-consent round trip (if the live grant ever actually dies) fails at Intuit's screen with `invalid redirect_uri` until added in the Intuit developer dashboard (found while investigating #201)

## Evidence & analysis

[[e2e-suite-red-since-252]] — sections B and C document the live-sandbox specs that self-skip when no grant exists.

Issues #171 (QBO stale token — premise disproven), #174 (Nylas absent), #175 (Gmail never measured),
#201 (QBO grant genuinely dead — root cause + fix).

## Metrics

`metrics/` — TBD. Candidate: `days-to-expiry` per provider grant, written by `--check` (no collector yet).

## Timeline

2026-09-09 | first run (issue #171) — probed both grants live from Doppler `keptcash/dev`. Intuit
returned 200 with `x_refresh_token_expires_in = 8707041` (~100.7 days, so mid-December 2026) and
did not rotate the token; Google exchanged cleanly with all three Gmail scopes. #171's stale-token
premise did not reproduce — its failing run predates the 03:46:37Z GH secret push. Shipped
`connect_sandbox --check` as this loop's instrument and re-ran it end to end: `+ qbo grant live,
100 days left` / `+ gmail grant live, scopes complete`, exit 0.
2026-09-09 | CI confirmation (run 34333588127, PR #184) — the first `ci.yml` run to execute
against the current `E2E_QBO_REFRESH_TOKEN` secret. *Seed dev data + connect the sandboxes*
printed `+ qbo connected` and `+ gmail connected`; `services.spec.ts:77` passed, and
`qbo-live.spec.ts:62` + `qbo-sync.spec.ts:37` **ran for real instead of self-skipping** — the
first time either has produced a result in CI. Suite ended 86 passed / 5 failed / 6 skipped;
none of the 5 are QBO (auth deep-link, Nylas hosted mailbox, invoice buckets, the RAG
vectorizer, rbac 401s). Issue #171 is closed out by evidence, not by a re-mint.
2026-09-10 | issue #201 — `e2e` went red on `services.spec.ts:77` again; `--check` and a direct
Intuit token-endpoint call both confirmed `E2E_QBO_REFRESH_TOKEN` was genuinely `invalid_grant`
this time, not a timing false alarm like #171. Root-caused: CI's static Doppler secret and the
dev tenant's own DB-stored, continuously-rotating token are two independent consumers of the same
Intuit grant — either one refreshing silently invalidates the other's copy, and nothing had ever
written the live app's rotated token back to Doppler. Fixed without a new OAuth consent round
trip: decrypted the dev tenant's own currently-valid `refresh_token`/`realm_id` straight out of
its `integrations` row (`APP_ENCRYPTION_KEY`) and pushed that into Doppler. Verified `--check` →
`+ qbo grant live, 100 days left`, `gh secret list` synced at `05:19:34Z`, and CI run 34440632389
green (`services.spec.ts:77`, `qbo-live.spec.ts:62`, `qbo-sync.spec.ts:37` all passed; 92 passed /
1 flaky `email-loop.spec.ts` timing, self-healed / 4 skipped `planned.spec.ts` fixmes / 0 hard
failures). Surfaced but not fixed: a duplicate `Dev Tenant` row in the local persisted DB, the
Gmail card's stale `ERROR` sync health, and a missing localhost redirect URI in Intuit's app
config (all now backlog). Closed #201 same day with the full writeup.
