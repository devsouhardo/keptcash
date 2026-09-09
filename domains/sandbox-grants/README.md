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

Issue #171's premise did not reproduce. Both grants are live: QBO has ~100 days left, Gmail
exchanges cleanly with all three scopes. #171's failing run (34307052800, 03:25:18Z) predates the
GH secret push at 03:46:37Z, so it was reading an older value — nothing about the token itself.
What survives the issue is the blind spot, not the bug: nothing measured grant life before CI hit
it. `--check` now does; wiring it to something that runs on its own is the open half.

## Backlog

- [ ] Nothing runs `--check` on a schedule, so the next lapse is still discovered by a red CI run — a monthly cron (or a nightly step that only warns) is the missing half
- [ ] `--check` covers no Nylas grant because the dev tenant has none at all; `nylas-loop.spec.ts` has skipped in every run — issue #174
- [ ] Google reports no refresh-token expiry, so Gmail's `--check` proves liveness but yields no countdown; find out whether that grant is in testing mode (7-day) or published — issue #175
- [ ] Decide whether an expired grant should hard-fail `ci.yml`'s e2e job. Today `connect_sandbox` failure is swallowed by `|| echo "::warning::"`, but `services.spec.ts:77` already fails on the same condition, so the guard may be redundant

## Evidence & analysis

[[e2e-suite-red-since-252]] — sections B and C document the live-sandbox specs that self-skip when no grant exists.

Issues #171 (QBO stale token — premise disproven), #174 (Nylas absent), #175 (Gmail never measured).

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
