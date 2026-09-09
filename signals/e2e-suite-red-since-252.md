---
kind: signal
category: observation
frequency: 7
sources:
  - https://github.com/ledgercross-team/ai-cash-recovery/actions/runs/34270345567
  - https://github.com/ledgercross-team/ai-cash-recovery/actions/runs/34275369131
  - https://github.com/ledgercross-team/ai-cash-recovery/actions/runs/34278651996
  - https://github.com/ledgercross-team/ai-cash-recovery/actions/runs/34299254367
  - https://github.com/ledgercross-team/ai-cash-recovery/actions/runs/34304710269
  - https://github.com/ledgercross-team/ai-cash-recovery/actions/runs/34305895333
  - https://github.com/ledgercross-team/ai-cash-recovery/actions/runs/34307052800
domain: [e2e-ci-watch]
status: actioned
---

The `CI` workflow's `e2e` job has been **red on every single run since #252** (2026-09-08T19:40Z,
PR `feat/e2e-user-flows`) through #258 (2026-09-09T03:41Z, merge of #161) — 7 consecutive runs,
across 3 unrelated PRs (e2e-user-flows itself, crabbox-vps config, lint-invariants) and every
`main` merge in between. (#259/#260 were manually cancelled by the repo owner and are excluded from
this analysis — not CI findings.)

`#252` is the PR that landed a large expansion of the e2e suite ("every screen, role, service and
worker loop as a user would use them", #159). The failures below all first appear in that run —
pre-existing gaps this suite is the first thing to actually exercise, not regressions the PR
itself introduced. **#159's own `LOG.md` entry already flagged 3 of these** ("sign-in loses the
deep link (lands on `/`)"; "the Doppler `E2E_QBO_REFRESH_TOKEN` is stale (Intuit rotated it)"; "the
LLM path has no ADC on the Mac mini and Gemini billing is prepay-empty") but none were filed
anywhere trackable, so they've sat unfixed through 7 straight red runs. What's new in this pass:
confirmation they're all still broken as of #258, the 2 unrelated bugs #159 didn't call out
(rbac.spec.ts:71's 500, integrations.spec.ts:102's validation gap), the exact aria-current and
kpi-recovered failure modes, and the fact that nylas-loop/email-loop/qbo-live/qbo-sync have never
run in *any* CI workflow, not just this one.

## A — same failure, every run (real regressions, not flaky)

These 5 failed identically in every run where the test was reached (#252-258). Not
QBO/Nylas/environment-related — genuine app bugs. Tracked
as issue #163 (parent) with sub-issues #164-168, one per bug below, in the same order.

1. **`tests/auth.spec.ts:71`** ([issue #164](https://github.com/ledgercross-team/ai-cash-recovery/issues/164)) — "a signed-out user deep-linking into the app lands on that page
   after signing in". `expect(page).toHaveURL(/\/payments$/)` — after completing TOTP (factor-two),
   the user lands on `/` instead of the originally-requested `/payments`. The deep-link is being
   dropped somewhere in the Clerk sign-in redirect chain (`frontend/middleware.ts`
   `unauthenticatedUrl`, per the test's own comment at line 80-81).
   `e2e/tests/auth.spec.ts:82`. Severity: high — breaks the "resume where you were" flow for every
   signed-out deep link, and MFA is mandatory per [[frontend-auth]].

2. **`tests/rbac.spec.ts:71`** ([issue #165](https://github.com/ledgercross-team/ai-cash-recovery/issues/165)) — "anonymous and forged requests are refused with 401 on every
   authenticated route". `expect([400,401,403]).toContain(unsigned.status())` — an unsigned POST to
   `/webhooks/clerk` returns **500**, not a clean 4xx. The webhook's signature check is throwing
   instead of returning a rejection. `e2e/tests/rbac.spec.ts:79`. Severity: high — an unauthenticated
   request crashing the handler is worth a look even though it's not exploitable data exposure.

3. **`tests/invoices.spec.ts:57`** ([issue #167](https://github.com/ledgercross-team/ai-cash-recovery/issues/167)) — "each bucket filter shows exactly the API's rows for that
   bucket...". `expect(locator('bucket-filter-90+')).toHaveAttribute("aria-current","true")` — gets
   `""`/`null`. The active bucket-filter link never gets `aria-current` set after being clicked.
   `e2e/tests/invoices.spec.ts:66`. Severity: low — accessibility/visual-state bug, not a data bug.

4. **`tests/lifecycle.spec.ts:43`** ([issue #166](https://github.com/ledgercross-team/ai-cash-recovery/issues/166)) — "a case's full lifecycle: create → read → update → close...".
   Fails at different sub-steps across runs (see below), suggesting it's downstream of engine/worker
   timing rather than one fixed bug:
   - Run #253: fails at the CREATE step — `blocker_type` expected `"missing_po"`, got `null` after a
     120s poll timeout (`e2e/tests/lifecycle.spec.ts:72`).
   - Runs #257/#258: fails later, at the dashboard step — `getByTestId("kpi-recovered")` expected
     `"$74,500.00"`, element not found within 10s (`e2e/tests/lifecycle.spec.ts:149`).
   Severity: high — this is the whole product's core loop (open → diagnose → recover → close).

5. **`tests/integrations.spec.ts:102`** ([issue #168](https://github.com/ledgercross-team/ai-cash-recovery/issues/168)) — "a manager's Nylas actions: ... creating the hosted
   mailbox shows the API's own answer verbatim". `expect(nylas-local-part.validity.valid).toBe(false)`
   received `true` for input `"Not Valid!"` — the local-part `<input>`'s client-side HTML validation
   (likely a `pattern` attribute) isn't rejecting a string containing a space and `!`.
   `e2e/tests/integrations.spec.ts:137`. Severity: low — client-side validation gap; the same test's
   next line (422 from the API) wasn't reached to confirm the server-side guard still holds.

## B — intermittent, traced to a CI-environment gap (not app bugs)

Tracked as issue #169 (parent) with sub-issues #170-172. Two different QBO-sandbox-connection
failure *shapes*, back to back in the same red streak:

- **Runs #252-256** ([issue #170](https://github.com/ledgercross-team/ai-cash-recovery/issues/170)) (2026-09-08T19:40Z → 2026-09-09T03:06Z, ~7.5h): QBO app credentials were
  entirely absent from the runner. `rbac.spec.ts:36` surfaced the raw cause verbatim: `admin POST
  /integrations/qbo/connect → 503 {"detail":"QBO_CLIENT_ID and QBO_CLIENT_SECRET are required"}`.
  This cascaded into 3 more failures every one of those 5 runs:
  - `tests/engine-loop.spec.ts:50` (open_cases never reaches DIAGNOSING — nothing to sync)
  - `tests/integrations.spec.ts:75` (Connect flow — `minted.authorize_url` is `undefined`)
  - `tests/services.spec.ts:50` ("open_cases is 228s overdue (interval 10m); the worker is not
    keeping up" — the queue backed up behind the failing QBO calls)

- **Runs #257-258** (2026-09-09T03:07Z-03:41Z): QBO_CLIENT_ID/SECRET were back, but the *dev
  tenant's* sandbox connection/grant wasn't seeded ([issue #171](https://github.com/ledgercross-team/ai-cash-recovery/issues/171)),
  and separately the pgai vectorizer never finished embedding (matches the already-known
  Gemini-billing gap — see git history `docs(kb): deploy is live; Gemini embeddings wait on
  billing, not keys`; [issue #172](https://github.com/ledgercross-team/ai-cash-recovery/issues/172)):
  - `tests/services.spec.ts:77` — "connected data sources report healthy" — `Error: qbo must be
    connected for the dev tenant (scripts/dev-local.sh connect-sandbox)`
  - `tests/rag.spec.ts:27` — "an uploaded PO is embedded automatically..." — `Error: waiting for
    the vectorizer...; pending: 2` / `pending: 3`, 180s timeout exceeded, both attempts
  - `tests/services.spec.ts:109` (#257 only, passed in #258) — "the LLM ... answers a real call
    (Gemini via GEMINI_API_KEY)" — flaky, not a hard fail every time; same account as #172, no
    separate issue filed for this one alone

Note these are two *different* QBO problems: #252-256's 503 means `QBO_CLIENT_ID`/`QBO_CLIENT_SECRET`
(the app's own OAuth client credentials) were absent from the GH Actions secrets entirely; #257-258's
"not connected for the dev tenant" is the dev tenant's OAuth *grant* missing/expired — likely the
same stale `E2E_QBO_REFRESH_TOKEN` already flagged in #159's `LOG.md` entry, a separate, longer-lived
issue. Whether the #252-256 client-credentials gap was a genuine secret outage or a runner fluke is
not determined here — worth asking whoever manages the GH Actions secrets (see backlog).

## C — never runs at all (skipped every single time, #252-258)

10 tests are skipped in every run of `ci.yml`'s `e2e` job. **Not all deserve equal concern:**

- **Expected, covered elsewhere:** `tests/acceptance.spec.ts:106` (§17 full acceptance scenario) —
  self-skips via `skipLoudly()` when its prerequisites are missing; it's deliberately run for real
  by the separate `acceptance.yml` workflow (daily-ish cron), which has been green the last 2 runs
  (2026-09-07, 2026-09-08). Not a gap.
- **Expected, deliberate placeholders:** 4 tests in `tests/planned.spec.ts` (`test.fixme`, "not
  built yet") — customer detail page (§5/§9), dashboard live KPIs, dispute-flag UI control,
  notifications. These are intentional markers for unbuilt v1 surfaces, not bugs.
- **Real coverage gap — never executes anywhere:** these 5 self-skip every run because no CI
  workflow (`ci.yml`, `mac.yml`, or `acceptance.yml`) ever seeds a live QBO/Nylas/Gmail sandbox
  connection for the dev tenant, so their `test.skip(status !== "connected", ...)` guards always
  fire. Confirmed by reading each spec's skip condition:
  - `tests/nylas-loop.spec.ts:52` — "the dev tenant has no connected Nylas mailbox" ([issue #174](https://github.com/ledgercross-team/ai-cash-recovery/issues/174))
  - `tests/email-loop.spec.ts:64,73,92,104` — real-Gmail-sandbox round trip, several skip guards ([issue #175](https://github.com/ledgercross-team/ai-cash-recovery/issues/175))
  - `tests/qbo-live.spec.ts:47` — "the dev tenant has no connected QuickBooks" (same cause as [issue #171](https://github.com/ledgercross-team/ai-cash-recovery/issues/171), no separate ticket)
  - `tests/qbo-sync.spec.ts:33,48` — "QuickBooks is not connected for the dev tenant" (409) (same cause as #171, no separate ticket)
  - `tests/audit-agent.spec.ts:106` — different reason, not an infra gap: "fewer than one page of
    audit entries in this tenant" (a seed-data-volume condition, will self-resolve as more audit
    rows accumulate) — not filed

These 4 real-integration specs (nylas-loop, email-loop, qbo-live, qbo-sync) have **never actually
executed in CI**, in any workflow, as far as this run of logs goes back. They exist only as
skip-guarded placeholders today. Tracked as issue #173 (parent) with sub-issues #174-175 for the
two not already covered by #171.

## Numbers per run (7 failed = same-run passed/skipped totals; see body above for identities)

| Run # | id | branch/event | failed | skipped | passed |
|---|---|---|---|---|---|
| 252 | 34270345567 | PR feat/e2e-user-flows | 9 | 13 | 70 |
| 253 | 34275369131 | main (merge of #159) | 9 | 13 | 70 |
| 254 | 34278651996 | PR feat/crabbox-vps | 9 | 13 | 70 |
| 255 | 34299254367 | main (merge of #160) | 9 | 13 | 70 |
| 256 | 34304710269 | PR ci/lint-invariants (1st push) | 9 | 13 | 70 |
| 257 | 34305895333 | PR ci/lint-invariants (2nd push) | 8 | 10 | 79 |
| 258 | 34307052800 | main (merge of #161) | 7 | 10 | 80 |

(#259/#260 excluded — manually cancelled by the repo owner, not CI findings.)

## Timeline
2026-09-09 | first triage pass (runs #252-258) — see body for the full breakdown into real
regressions (A), CI-environment gaps (B), and always-skipped tests (C).
