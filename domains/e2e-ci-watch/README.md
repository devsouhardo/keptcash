---
kind: domain
domain: e2e-ci-watch
status: active
goal: no e2e CI failure or skip goes unnoticed — every red `e2e` job and every silently-skipped test gets triaged to a real cause (regression vs. environment gap vs. known flake) before it's dismissed
cadence: manual
---

# e2e-ci-watch — triage the `e2e` GitHub Actions job

Pulls recent `CI` workflow runs via `gh run list` / `gh run view --log`, reads the Playwright
`e2e` job's raw output (not just the green/red dot), and separates what's actually happening into
three buckets: real product regressions, environment/secrets gaps in the CI runner, and tests that
never execute at all (skipped) because their prerequisites aren't met. Consumes: GitHub Actions run
logs. Produces: `signals/` entries for anything durable, or a Timeline note when a run is clean.

## Current focus
`e2e` has been red on every CI run since #252 (2026-09-08T19:40Z) — see [[e2e-suite-red-since-252]].
**Bucket A is closed out.** All 5 sub-issues (#164 auth deep-link, #165 webhook 500, #166 KPI tile,
#167 aria-current, #168 Nylas input) are fixed, TDD'd against their named spec, verified green in
real GitHub Actions CI on each PR branch, and merged to `main`: #164→PR #183, #165→PR #182,
#166→PR #180, #167→PR #185, #168→PR #186. Parent issue #163 closed 2026-09-09 with its sub-issue
checklist updated to link each PR.
Bucket B (3 CI-environment gaps) is filed as #169 (parent) with
sub-issues #170 (missing QBO secrets window, high), #171 (stale QBO refresh token, medium), #172
(vectorizer stuck — root-caused as a 1536-vs-3072 embedding-dimension bug, not billing; fixed by
migration 0015 plus a `ci.yml` fix to start the `vectorizer` service, confirmed green in CI run
34348243389, PR #187 open, medium). Bucket C (2 of the always-skipped tests — the 2 not already covered
by #171) is filed as #173 (parent) with sub-issues #174 (Nylas mailbox, medium) and #175 (Gmail
sandbox, medium). Separately, the `Acceptance (§17)` nightly workflow (a different workflow, same
domain) failed its first non-trivial run over a Vertex AI/`GCP_SA_KEY` dependency neither job
actually needed — root-caused, fixed by dropping Vertex entirely in favor of `GEMINI_API_KEY`
(already used everywhere else in this repo), verified live, and #176/#177/#178 all closed via
PR #179 (merged) — see [[acceptance-yml-gcp-auth-gap]]. **Bucket C is closed out.** #174 (Nylas)
and #175 (Gmail) both fixed — PR #188 and PR #189, merged 2026-09-09 — and parent #173 closed.
Neither needed the fresh OAuth consent the tickets assumed; both were missing wiring in
`connect_sandbox.py`/`ci.yml`, same shape as #171's own resolution. Both specs ran for real in
CI for the first time ever, surfacing two new findings tracked separately (not folded into
bucket C): #190 (Nylas sandbox org hit its agent-mailbox grant quota) and #191 (a clear
promise-to-pay reply classified `HUMAN_REVIEW` instead of routed automatically). **Bucket B is
closed out too.** #171 (PR #184) and #172 (PR #187) both merged 2026-09-09; parent #169 closed.
#171's "stale token" framing was also wrong — the grant was live, CI just hadn't run against a
recently-pushed secret yet; the real fix was `connect_sandbox.py --check`, a `sandbox-grants` loop
instrument that reports grant health without waiting for CI to go red. #172's "billing" framing
was wrong too — the Gemini key worked fine; the real bug was a 1536-vs-3072 embedding-dimension
mismatch (migration 0015) plus `ci.yml` never starting the `vectorizer` service. All three buckets
(A, B, C) are now closed. One more new finding, unrelated to either PR: #192 (QBO sandbox
rate-limited from today's own cumulative live-testing volume — a false-positive-looking cascade of
`qbo-live`/`qbo-sync`/`services.spec.ts` failures in #172's own merge-verification run, traced back
to request volume, not code). A fresh baseline run on `main` (34375507055, the first run all day
not mid-verification of some PR) surfaced one more real finding: `invoices.spec.ts:57` fails the
*exact same assertion* deterministically, not randomly — filed and fixed as #193 (PR #194).
#192 (QBO throttle) got a real, minimal, well-scoped fix too (PR #195, dispatched to a Sonnet
high-effort worker): enriched the already-correct 429 handling's error message with Intuit's own
fault detail, and a deliberate decision *not* to demote `qbo-live.spec.ts` to nightly, argued
in the PR body. #190/#191 got real fixes (PR #196, PR #199), and verifying #196 surfaced one
more finding, #197 (audit cursor pagination under concurrent writes), fixed via PR #198. All
three closed 2026-09-10 (#190 after confirming its "delete stale grants" follow-up no longer
applies — the org holds only 3 legitimate grants). This domain then sat at zero open issues until
2026-09-13, when the 4 remaining `planned.spec.ts` fixmes (dashboard KPIs, flag-dispute UI,
customer detail, notifications) were scoped into #202 (parent) with 7 sub-issues, #207-213 — see
Backlog. **#202 is now closed too**, all 4 surfaces merged to `main`: #207→PR #216, #209→PR #217,
#210→PR #215, #212→PR #218, #208→PR #219, #211→PR #221, #213→PR #220 (#211/#212 needed a manual
close since their PRs didn't carry a `Closes #` keyword). This domain is back to zero open issues
of its own. Next: resume fresh-baseline `e2e` runs on `main` whenever there's reason to believe
something's changed (new feature merged, dependency bump, etc.) rather than on a fixed cadence.

## Backlog
- [x] File issues for bucket A (the 5 always-failing tests) — #163 (parent) with sub-issues
      #164-168, priorities set, parent blocked-by all 5
- [x] File issues for bucket B (the 3 CI-environment gaps) — #169 (parent) with sub-issues
      #170-172, priorities set, parent blocked-by all 3
- [x] File issues for bucket C (the 2 never-run specs not already covered by #171) — #173 (parent)
      with sub-issues #174-175, priorities set, parent blocked-by both. qbo-live/qbo-sync need no
      separate ticket — they unblock for free once #171 lands.
- [x] File issues for the `Acceptance (§17)` Google-auth failure — #176 (parent) with sub-issues
      #177-178, priorities set, parent blocked-by both
- [x] Root-caused and fixed the Google-auth failure — turned out `GCP_SA_KEY`/Vertex was never
      functionally needed (`GEMINI_API_KEY` already covers both the LLM calls and, unconditionally,
      embeddings — no Vertex embeddings path exists in this repo). PR #179 drops Vertex entirely
      instead of adding the secret or a guard. Verified live (see [[acceptance-yml-gcp-auth-gap]]).
      #176/#177/#178 closed with updates explaining the actual resolution.
- [x] Get PR #179 reviewed + merged
- [x] Fix bucket A's 5 sub-issues (#164-168) — each TDD'd against its named `e2e` spec line, run in
      parallel via Codex/Orca orchestration (isolated worktrees; the shared `dev-local.sh` stack's
      fixed ports/tmux session meant serializing local reproduction, real GitHub CI did not have that
      constraint).
- [x] Merge PR #183/#182/#180/#185/#186 (#164-168), each once its own `e2e` CI job confirmed the
      named spec green; close parent #163 (checklist updated with PR links, closed 2026-09-09).
      Cancelled every merge-triggered CI run afterward (main's `e2e` is a known long red run —
      no value re-proving the bucket-A regressions per-PR evidence already covers).
- [x] Delete the 6 now-merged branches (`git push origin --delete`, cross-checked against GitHub's
      merged-PR list rather than `git branch --merged`, since squash merges break ancestry-based
      detection) — kept branches with open PRs and one PR-less orphan (`fix/e2e-live-coverage`,
      unexamined).
- [x] Fix bucket C's 2 sub-issues (#174-175) — dispatched as 2 parallel Sonnet-high-effort workers
      via Orca orchestration (isolated top-level worktrees; both touched
      `backend/app/connect_sandbox.py` and `.github/workflows/ci.yml`, an expected overlap
      resolved by merging #175 first, then merging `main` into #174's branch and resolving by
      hand). Both PRs opened, verified, and merged 2026-09-09: #174→PR #188, #175→PR #189.
      Parent #173 closed with a comment explaining what was actually wrong (a missing wiring
      step, not OAuth) and cross-linking #190/#191.
- [x] Fix bucket B's remaining 2 sub-issues (#171, #172) — both PRs (#184, #187) predated bucket
      C and needed a 2-round merge-conflict resolve against `main` each (round 1: pick up
      #174/#175's `connect_sandbox.py`/`ci.yml`/doc changes; round 2, #172 only: pick up #171's
      doc changes after #171 merged first). Verified each PR's own named spec green in its own
      real CI run before merging: #171 → `services.spec.ts:77`, `qbo-live.spec.ts`,
      `qbo-sync.spec.ts`; #172 → `rag.spec.ts:27` (12-13s, 3 separate runs). Closed #171 and
      parent #169 with comments explaining what was actually wrong in each (neither was what its
      own ticket assumed) and cross-linking #192.
- [x] #190 — Nylas sandbox org's agent-mailbox grant quota exhausted. Fixed with a find-or-create
      lookup in `connect_nylas()` (PR #196, merged) so repeat CI runs stop consuming new grants.
      Live-checked the "delete stale grants" follow-up before closing: the org holds only 3
      grants total, none look like orphaned duplicates from the incident — nothing safe to
      delete. Closed with that finding; if `403` recurs, the only lever left is raising the
      plan's quota with Nylas (account/billing, not code).
- [x] #191 — classifier/router sent a clear "we'll pay by Friday" reply to `HUMAN_REVIEW`
      instead of `PROMISE_TO_PAY`. Root cause was downstream of classification: Gemini already
      scored it `PAYMENT_SCHEDULED` above the routing floor, but `record_promise` couldn't parse
      "Friday" as an ISO date and escalated. Fixed with deterministic weekday-date extraction in
      `classify_reply` (PR #199, merged, dispatched to a Codex worker via Orca orchestration).
      Verified live: `nylas-loop.spec.ts:60` passed for real in CI, case landed in
      `PROMISE_TO_PAY`.
- [x] #197 — `audit-agent.spec.ts:112` cursor pagination assumed `id` order tracks `at` order;
      broke under concurrent writes since `audit_log.at` used `now()` (transaction-start time)
      while `id` is assigned at `INSERT` execution. Surfaced only once #190's fix let enough
      traffic through for the test to stop self-skipping on low data volume. Fixed by switching
      the `audit()` insert to `clock_timestamp()` (PR #198, merged, dispatched in parallel with
      #191's worker, disjoint file scopes, isolated worktrees, no conflicts). Verified live:
      `audit-agent.spec.ts:100` passed for real in CI.
- [x] Re-run `e2e` on current `main` fresh (not mid-verification) to see the real baseline now
      that buckets A, B, and C are all closed. Result (run 34375507055): 89 passed, 1 hard fail
      (`invoices.spec.ts:57`, filed as #193), 2 flaky (`email-loop.spec.ts`, `qbo-live.spec.ts`),
      5 skipped (4 deliberate fixmes + `nylas-loop.spec.ts` on #190). `acceptance.spec.ts` (§17)
      passed for real in the regular `e2e` job for the first time (18.1m) — the sandbox is now
      fully wired enough to run it, not just self-skip.
- [x] Root-caused and fixed #193 — `invoices.spec.ts:57` always failed the identical assertion
      (line 88, the `notDue` fixture, never line 87's `settled`) across all 6 runs today: `/invoices
      ?limit=100` orders `due_date asc` and truncates server-side, and `notDue` (due 10 days in the
      *future*) always sorts last, so it silently drops off the page once the tenant has ~100+
      other invoices — which now happens routinely since #171/#174/#175 made `qbo_sync` run
      continuously against a real, ever-growing QBO sandbox company. Not a product bug — the
      test wrongly assumed its own seeded row would land on page 1 of an unbounded list. Fixed by
      checking `GET /invoices/{id}` instead (PR #194, merged); re-run confirmed 0 hard failures for
      the first time all day (91 passed, 1 unrelated flake, 5 skipped).
- [x] Fix #192 — dispatched to a Sonnet-high-effort Orca worker. Investigated both of the issue's
      own suggested angles rather than implementing either speculatively: (1) `qbo_sync`'s 429
      handling turned out to already be correct (typed `QBORateLimitError`, backed off via the
      shared `retry_or_fail` policy) — only the message was a generic "QBO API rate limited the
      sync" with none of what Intuit actually sent; enriched it with the fault detail + `Retry-After`
      so a human sees "sandbox throttle" not a mystery. (2) considered demoting `qbo-live.spec.ts`
      to nightly (parallel to `acceptance.spec.ts`) but argued against it in the PR body — that
      spec's own doc comment already frames it as the deliberately-light every-PR real-QBO smoke
      test, and today's throttle came from a multi-PR verification burst, not its everyday
      footprint; cutting per-PR coverage to guard against a burst that resolves itself on its own
      would be the wrong trade. PR #195 needed a merge-conflict resolve to pick up #193/#194 (clean,
      no conflicts) and 2 reruns for an unrelated Google Chrome apt-repo outage (`Hash Sum
      mismatch` fetching `dl.google.com`'s package index, nothing to do with this repo) before
      landing fully green (91 passed, 1 unrelated flake, 5 skipped). Merged 2026-09-09.
- [ ] Watch the next scheduled `Acceptance (§17)` nightly run to confirm it stays green outside a
      manual dispatch too (PR #179 merged 2026-09-09)
- [ ] `ci-secrets` (new sibling loop, opened by PR #181/#170) fixed the QBO-secrets-missing bucket-B
      symptom with a fail-fast preflight; its own backlog (Doppler→GH-Actions auto-sync cutover) is
      out of scope here but worth tracking from this domain too
- [x] Track #202's 7 sub-issues (#207 dashboard-KPIs backend, #208 dashboard-KPIs frontend,
      #209 flag-dispute UI, #210 customer-detail backend, #211 customer-detail frontend,
      #212 notifications backend, #213 notifications frontend) through review, real-CI
      verification, and merge — same pattern as buckets A/B/C. Wave 1 (#207/#209/#210/#212,
      independent) dispatched as 4 parallel Sonnet-high-effort Orca workers, isolated top-level
      worktrees, `run_53baecf156d7`; wave 2 (#208/#211/#213) dispatched as Codex workers once each
      backend counterpart merged. All 7 merged 2026-09-13: #216/#217/#215/#218/#219/#221/#220.
      Caught and fixed 2 defects before accepting completion — 3 wave-2 workers self-reported
      done while the real e2e run/PR hadn't happened (new worktrees lacked a Doppler project
      link), and one PR's evidence screenshots were referenced but never uploaded. Parent #202
      and #211/#212 (needed a manual close, no `Closes #` keyword in their PRs) all closed.

### Bucket D — the suite's own trustworthiness (opened 2026-09-10)
Not "is CI red" but "would CI even tell us". Three specs that cannot be trusted today, each a
NON-quota cause (the Gemini/Nylas 429s of 2026-09-10 are tracked separately, below):
- [ ] `cases.spec.ts:97` — flaky in CI (34446178698, 34447706130, 34449887056) and fails at 0ms
      in a local full-suite run, taking the file's other 5 tests to `skipped` with it. Passes
      alone. So: cross-spec state, a `beforeAll`/fixture failure, not the test body.
- [ ] `email-loop.spec.ts` — **never once observed green**, in any run, ever. PR #205 fixed the
      structural half (both polls declared budgets larger than the 60s per-test cap, so neither
      could return; and the retry skipped at the AWAITING_APPROVAL guard, so a failure reported
      as "flaky" and exited 0). Open question: `gmail_send.py:234-241` routes the send through
      Nylas whenever a Nylas grant is connected, which CI's `connect_sandbox` always does — yet
      the spec asserts arrival via the GMAIL mailbox and ingest via `gmail_poll`. If that
      pairing cannot work, the spec is structurally unable to pass in CI's configuration.
- [ ] `qbo-live.spec.ts:62` — flaky in 34448115900. Suspect: PR #205 tightened its poll
      intervals (5s→2s, 3s→1s) against a sandbox documented to throttle (#192/#195). If that is
      the cause, revert to a slower interval — the speed win there was marginal.

**Standing lesson from 2026-09-10:** never push several PRs concurrently while any of them still
runs the §17 spec. Four parallel runs burned the day's Gemini and Nylas allowances between them
and made every live spec unreadable for hours. Sandboxes are shared, singular and rate-limited —
serialise CI runs that touch them. This is the same contention that makes `--shard` a bad fit for
this suite.

## Evidence & analysis
[[e2e-suite-red-since-252]]
[[acceptance-yml-gcp-auth-gap]]

## Metrics
`metrics/` — not wired up yet. Would want: red/green streak length per workflow, failing-test
frequency, skip count per run. TBD collector.

## Timeline
2026-09-09 | test run — read `CI` workflow run logs for runs #252-258 (the full red streak since
the e2e-user-flows suite expansion landed). Found 5 tests failing on literally every run
regardless of branch (real regressions), 3-4 more failing intermittently and traced to a CI-side
QBO secrets/sandbox-connection gap, and 9 tests that never run in any workflow (4 are deliberate
`fixme` placeholders, 5 are live-integration tests that self-skip because no workflow ever seeds a
QBO/Nylas/Gmail sandbox connection for the dev tenant). Filed [[e2e-suite-red-since-252]].
2026-09-09 | issue filing — opened #163 (parent, priority: high) tracking bucket A, with sub-issues
#164-168 (one per bug, `--parent` linked), each with a `bug`/component label + a priority label
(high/high/high/low/low) and #163 marked `--add-blocked-by` all 5. New labels created:
`priority: high|medium|low` (didn't exist in this repo before).
2026-09-09 | issue filing — opened #169 (parent, priority: high) tracking bucket B, with sub-issues
#170 (missing QBO secrets, high), #171 (stale QBO refresh token, medium), #172 (Gemini billing
empty, medium — cross-linked to the pre-existing backlog line in `domains/l4-payments-rag-evals`
rather than treated as a new find). #169 marked `--add-blocked-by` all 3.
2026-09-09 | issue filing — opened #173 (parent, priority: medium) tracking bucket C, with
sub-issues #174 (nylas-loop never runs, medium) and #175 (email-loop never runs, medium — Gmail
half of #37's already-known credential gap). Deliberately did not file qbo-live/qbo-sync (same
root cause as #171), acceptance.spec.ts (covered by acceptance.yml), planned.spec.ts's 4 fixmes
(intentional), or audit-agent's data-volume skip (self-resolving) — kept the "log every skip"
instruction from producing duplicate or noise tickets. #173 marked `--add-blocked-by` both.
2026-09-09 | test run + issue filing — `Acceptance (§17)` (a separate nightly workflow, not
`ci.yml`) failed run #3, its first non-trivial run (sandbox secrets only just became present).
Root cause: `GCP_SA_KEY` isn't a repo secret at all, and unlike `ci.yml`'s `evals` job,
`acceptance.yml` has no guard to skip cleanly without it — hard-fails the whole job instead. Filed
[[acceptance-yml-gcp-auth-gap]], opened #176 (parent) with sub-issues #177 (add the secret, high)
and #178 (add the missing guard, medium — this one's a real code fix, not just ops). #176 marked
`--add-blocked-by` both.
2026-09-09 | root cause + fix — a follow-up question ("Vertex key or AI Studio key?") led to
actually reading `backend/app/ai/llm.py::_client()`: `GEMINI_API_KEY` was always checked first and
routes to the Developer API, which is what production already runs on exclusively
(`docs/DEPLOY.md`); embeddings (pgai vectorizer + `retrieve.py`) have no Vertex path at all,
anywhere. So `GCP_SA_KEY` was pure extra surface for `acceptance.yml`/`evals`, not a real
requirement. Opened PR #179: drops `google-github-actions/auth@v2` +
`GOOGLE_CLOUD_PROJECT`/`GOOGLE_CLOUD_LOCATION` from both jobs, switches both to `GEMINI_API_KEY`
matching `ci.yml`'s `e2e` job. Verified live via `gh workflow run acceptance.yml --ref
fix/176-acceptance-evals-use-gemini-api-key` —
https://github.com/ledgercross-team/ai-cash-recovery/actions/runs/34329196965, full green
including the actual §17 spec running for the first time (skips loudly on its own already-known,
unrelated dev-tenant-integrations gap, not a new failure). Closed #176/#177/#178 with comments
explaining the real resolution (#177 in particular closed without doing what it literally asked —
adding the secret — since the fix removes the need for it). PR #179 open, not merged.
2026-09-09 | bucket A fixed — dispatched #164-168 as 4 parallel Codex workers via Orca
orchestration (`orca orchestration worker-start`), each in its own top-level worktree so code
edits never collided (5 fixes land in 5 disjoint files); #167+#168 chained onto one worker since
both were small, low-priority, and independent. Real conflict found mid-run: `scripts/dev-local.sh`
hardcodes its ports and tmux session name, so only one worktree's local stack can run at a time —
coordinated a hand-off queue (#166 → #164 → #167/#168) rather than letting workers race or kill
each other's stacks; also caught a worker that drifted into running the whole e2e suite instead of
its one scoped spec, and redirected it. Root causes, once reproduced: #164 middleware.ts didn't
forward `redirect_url` through Clerk's password+MFA redirect chain; #165's webhook handler didn't
catch `EmptyWebhookSecretError` (a `standardwebhooks` exception distinct from the ones it already
caught); #166's dashboard hid the *entire* KPI grid (not just staleness) whenever `total_ar_cents`
hit zero, which a full settlement does immediately; #167's bucket link comparison silently lost the
`+` in `90+` to URL-decoding-as-space; #168's `pattern` regex needed the hyphen escaped for the
browser's `v`-flag parser. All 5 verified against their named `e2e` spec line, both locally and
then for-real in GitHub Actions CI on the PR branch itself (`gh run view --log`, grepped for the
exact spec) — #164/#165/#166 (PR #183/#182/#180) came back green in CI and were squash-merged to
`main`; #167/#168 (PR #185/#186) were still mid-CI when checked. No AI attribution in any commit/PR
per standing preference; none of the 5 PRs were merge-auto-approved blanket — each was reviewed and
merged individually once its CI confirmed the fix.
2026-09-09 | bucket A closed out — #185 (#167) and #186 (#168) finished CI green on their named
specs (`invoices.spec.ts:57`, `integrations.spec.ts:102`) and were merged the same way as the first
three. Every merge-triggered CI run on `main` was cancelled immediately after merge (8 runs across
the 5 PRs) rather than left to burn ~35min each re-proving the still-open bucket-A/B regressions
that per-PR CI already covered. Separately reviewed and merged PR #181 (#170, a different
contributor's fix: a fail-fast secrets preflight in `ci.yml`'s `e2e` job) — its branch had a real
merge conflict against this session's own `LOG.md`/`CLAUDE.md` edits (cut before them), resolved by
merging `main` into the PR branch and keeping both sets of entries in order. Verified #181 by diffing
CI run #252 (baseline, no QBO secrets, 9 failed) against #265 (#181's own CI, secrets present): the
5 QBO-caused failures (`rbac.spec.ts:36`, `engine-loop.spec.ts:50`, `integrations.spec.ts:75`,
`services.spec.ts:50`, `lifecycle.spec.ts:43`) are all gone, confirming the preflight's target
symptom is fixed (bucket B's root secrets gap, not the guard itself, since all secrets were already
present when #265 ran). With all 5 sub-issues closed, closed parent #163 with a comment linking each
PR and updated its sub-issue checklist. Deleted the 6 merged branches afterward (see Backlog).
2026-09-09 | #172 — not billing: the live key embeds fine (HTTP 200). The vectorizer aborted on
every document because Gemini returned a 3072-dim vector where the column wanted 1536 — 0014
declared the size to pgai but never to the API. Fixed by
`backend/migrations/0015_embedding_output_dimensions.sql`; see [[embedding-pipeline]].
2026-09-09 | #172 CI-environment gap — migration 0015 alone did not turn CI green. CI run
34339264263 still failed `rag.spec.ts:27`, because the `e2e` job's "Start Postgres" step only
ever ran `docker compose up -d db`, never starting the `vectorizer` service — so `rag.spec.ts`
could never pass there regardless of credentials or config. This is squarely a CI-environment
gap, not a product regression: `test_vectorizer.py` already passed locally against the real
worker image. Fixed in `ci.yml` by starting `vectorizer` after `db` is healthy and adding
`GEMINI_API_KEY` to the required-secrets preflight; see [[embedding-pipeline]]. Not yet confirmed
in a CI run.
2026-09-09 | #172 confirmed fixed in CI — run 34348243389 is fully green: `rag.spec.ts:27` passes
in 7.4s and the whole `e2e` job is green (91 passed, 6 skipped). This clears bucket B's #172 item;
see [[embedding-pipeline]].
2026-09-09 | bucket C fixed — dispatched #174 and #175 as 2 parallel Sonnet-high-effort Codex-style
workers via Orca orchestration (`worker-start`, isolated top-level worktrees), briefed with the
exact schema/pattern investigation already done up front: both tickets' own "needs fresh OAuth
consent" framing turned out wrong (same shape as #171). #174: `connect_sandbox.py` never touched
Nylas at all — `connectors/nylas.py` already had a no-OAuth hosted-mailbox path
(`create_agent_account`, needing only `NYLAS_API_KEY`/`NYLAS_AGENT_DOMAIN`, both already GH
secrets) that nothing called. #175: `email-loop.spec.ts` reads `E2E_GMAIL_CASE_ID`, a case the
spec's own comment admitted was "a one-time manual row, outside this issue's file scope to
automate" — nothing ever seeded it. Both workers TDD'd their fix, opened PRs (#188, #189), and
reported done within ~5 minutes.
Both PRs touch the same two files (`connect_sandbox.py`'s `main()`, the same `ci.yml` step) —
the expected overlap flagged when dispatching. Verified #175 live first (run 34349791237):
`email-loop.spec.ts` passed (23.6s), `E2E_GMAIL_CASE_ID` flowed through `$GITHUB_ENV` correctly;
merged immediately (no reason to hold it on #174's slower path). #174's first live run
(34349772343) actually ran `nylas-loop.spec.ts` for real for the first time ever — got through
send → deliver → ingest → classify, then failed a real assertion (promise-to-pay reply routed to
`HUMAN_REVIEW`, filed as #191) — proof the wiring itself works. That same run also surfaced a
second bug I fixed directly (not re-delegated): `connect_nylas()` used the shared `_store()`
helper, which never wrote `sync_health.email`, so `services.spec.ts:98` (which reads it exactly
as the real OAuth callback `nylas._save_grant` sets it) failed — added an `extra_health` param to
`_store()` and 1 assertion; all 11 tests green.
Rebasing #174 onto `main` after #175 merged surfaced the file-level conflict as expected;
resolved by hand (qbo → gmail → seed_gmail_case → connect_nylas, in that order). Re-running CI
after that resolve caught a live `403 Maximum number of grants reached for Organization` from
Nylas's sandbox org (repeated live testing during this same verification exhausted it — filed as
#190) — and under the pre-resolve ordering (nylas before the gmail seed), that failure was
silently discarding an already-successful Gmail case seed too, since `main()` aborts on the first
unhandled exception. Reordered `connect_nylas()` to run last so an independent provider's failure
can't take down QBO/Gmail's working path, and changed `ci.yml` to capture `E2E_GMAIL_CASE_ID`
from `connect_sandbox`'s output unconditionally rather than only on exit 0 — a real fix, not just
conflict resolution, directly evidenced by the run that triggered it. Final run (34357532637)
confirmed: QBO/Gmail/case-seed all still succeed despite Nylas's exhausted quota,
`nylas-loop.spec.ts` skips loudly (by design) instead of failing, `email-loop.spec.ts` passed
(flaky-then-retry-pass, a pre-existing suite timing characteristic also seen intermittently on
`invoices.spec.ts`/`rag.spec.ts`, unrelated to this change). Merged #174. Closed #174 and parent
#173 with comments explaining what was actually wrong and cross-linking #190/#191. Filed #190
(Nylas grant quota) and #191 (classification miss) separately rather than folding them into
bucket C. Cancelled the merge-triggered `push` CI runs on `main` after both merges.
2026-09-09 | bucket B closed — verified PR #184 (#171) and PR #187 (#172) each against their own
real CI run before merging. Both predated bucket C, so each needed `main` merged in and its
conflicts resolved by hand: #184 (`connect_sandbox.py`'s `check_grants()`/`--check` inserted
alongside `connect_nylas`/`seed_gmail_case`, `LOG.md`/`CLAUDE.md` append-order) and #187
(`CLAUDE.md`/`LOG.md` append-order twice — once against `main`, once again after #171 landed
first, since both add a domain name to the same list line). #171's own named specs
(`services.spec.ts:77`, `qbo-live.spec.ts`, `qbo-sync.spec.ts`) came back green in its own CI run
(34362661159, after an unexplained mid-run cancellation on the first attempt — rerun via
`gh run rerun --failed`, no code involved). #172's own target (`rag.spec.ts:27`) came back green
in 3 separate runs across today (34351222852: 12.8s; 34362913505: 7.3s; 34369156185, its final
merge-verification run: 12.9s) — the last of those runs also showed a NEW cascade of QBO-related
failures (`qbo-live`, `qbo-sync`, `services.spec.ts:50/77`, worker reporting
`qbo_sync is 157s overdue; the worker is not keeping up`) that looked like a regression from #172
at first glance, but traced back to QBO's own sandbox rate limit — first observed hours earlier
(run 34349791237, `429 ThrottleExceeded`, well before #172's changes existed on that branch) and
worsening from the day's own cumulative live-QBO testing volume, not from `rag.spec.ts`'s
unrelated vectorizer path. Filed #192 rather than block or misattribute the merge. Merged both;
closed #171 and parent #169 with comments explaining what each ticket got wrong (neither #171's
"stale token" nor #172's "billing" framing was the real cause) and cross-linking #192. Cancelled
every merge-triggered `push` CI run on `main` after each merge (including two from an earlier
docs-only KB commit, on request).
2026-09-09 | fresh baseline + #193 found and fixed — pushed an empty commit (`ci.yml` has no
`workflow_dispatch` trigger) to get the first real "just see where main stands" `e2e` run all day
(34375507055), on request. Result: 89 passed, 1 hard failure, 2 flaky, 5 skipped —
`acceptance.spec.ts` (§17) passed for real for the first time in the regular job (18.1m), not
just its own nightly workflow. The 1 hard failure, `invoices.spec.ts:57`, was asked to be
investigated: pulled the exact failure detail from all 6 of today's independent runs (different
PRs, different diffs) and found it was the *identical* assertion every single time (line 88, the
`notDue` fixture) — never line 87's `settled` — which ruled out ordinary flakiness. Read
`backend/app/routes/invoices.py`: `GET /invoices?limit=100` orders `due_date asc` and truncates
server-side; `notDue` (due 10 days in the *future*) always sorts last, so it silently drops off
the page once ~100+ other invoices exist with earlier due dates — a threshold only routinely
crossed since #171/#174/#175 made `qbo_sync` run continuously against a real, ever-growing QBO
sandbox company. Filed #193, fixed by checking `GET /invoices/{id}` instead of a list page (PR
#194) — immune to how many other invoices exist. Verified live: re-run came back with 0 hard
failures for the first time all day (91 passed, 1 unrelated flake, 5 skipped). Merged, closed
#193 (auto), cancelled the resulting merge-triggered CI runs.
2026-09-09 | #192 fixed — dispatched to a Sonnet-high-effort Orca worker (same Run as bucket C's
workers), reusing the existing orchestration Run rather than creating a new one. It investigated
both of #192's own suggested angles for real rather than implementing either speculatively:
`qbo_sync`'s 429 handling was already correct (typed error, backed off via the shared retry
policy) — only the message was generic, so it now folds in Intuit's fault detail + `Retry-After`;
and it considered but argued against demoting `qbo-live.spec.ts` to nightly, citing the spec's
own doc comment (it's deliberately the light every-PR smoke test, distinct from
`acceptance.spec.ts`) and that today's throttle was a multi-PR verification burst, not
`qbo-live`'s everyday footprint. Reviewed the diff myself before merging (small, well-tested,
`_throttle_message()` degrades safely with no body/header). PR #195 needed one clean
merge-conflict resolve (picking up #193/#194, no conflicts) and 2 reruns for an unrelated Google
Chrome apt-repo outage (`Hash Sum mismatch` on `dl.google.com`, waited 10 minutes, retried,
recovered) before landing fully green. Merged, closed #192 (auto), cancelled the resulting
merge-triggered CI runs. Nothing bucket- or issue-shaped remains open in this domain; #190/#191
are the only standing follow-ups.
2026-09-10 | #197 filed + #190/#191/#197 all closed — a fresh baseline `e2e` run (verifying
PR #196's own Nylas find-or-create fix) got further than ever before (91 passed instead of dying
early on the grant 403) and surfaced a new deterministic failure: `audit-agent.spec.ts:112`
cursor pagination, root-caused to `audit_log.at`'s `now()` vs. `id`'s `INSERT`-time assignment
diverging under concurrent writers. Filed as #197. Dispatched #191 and #197 as two parallel
Codex workers via Orca orchestration (`run_5559b48dd31d`, disjoint file scopes, isolated
top-level worktrees, no conflicts) — both landed real fixes (PR #199, PR #198), each verified
green against its own named spec in real CI before merging. Cancelled the resulting
merge-triggered CI runs both times. Then closed #190 too: re-checked its "delete stale grants"
follow-up live instead of assuming it still applied — the org only holds 3 grants today, none
look orphaned, so there's nothing to delete; closed with that finding on the issue. This domain
now has zero open issues of its own.

**2026-09-10 — the wall-clock work reframed this domain's job.** CI went 27m45s -> 10m51s (PRs
#203-#206; see LOG). The headline find was not a slow test but an inverted gate: `acceptance.spec.ts`
ran 17.5 min on every PR (74% of all e2e test time) while the nightly built to run it skipped in
~10s and had **never once executed it**. Two specs were also found unable to fail at all —
`email-loop` (budgets above the test cap, then a retry that skipped into "flaky" green) and
`integrations` (burning a Nylas grant per run, then passing on the error branch once the quota
went). That is the new focus: **bucket D below — not "is CI red" but "would CI even tell us".**

2026-09-10 | test run — audited the whole GitHub Actions pipeline for wall-clock, then shipped it:
PRs #203 (§17 off the PR path + the nightly's missing `connect_sandbox`), #204 (overlapped e2e
setup, 159s->116s; concurrency group; job timeouts; node24 actions), #205 (double `/` render in
`signedIn`, poll intervals, email-loop budgets), #206 (Nylas find-before-create). `Run e2e`
24m59s -> 8m26s, verified green in run 34444169386. Merged all four on a "no new failures vs
main's own baseline" standard rather than green, because main itself was failing 3 specs on
exhausted Gemini/Nylas quotas — which I caused by pushing four PRs concurrently while each still
carried §17. Opened bucket D for the three remaining NON-quota failures and dispatched one agent
per spec.
2026-09-13 | issue filing (already done, tracked here) — the 4 remaining `planned.spec.ts` fixmes
(dashboard live KPIs, flag-dispute UI, customer detail, in-app notifications) scoped into #202
(parent) with 7 sub-issues #207-213, backend/frontend split, dependency order #207→#208, #209
(independent), #210→#211, #212→#213. Started execution: wave 1 (#207/#209/#210/#212, mutually
independent) dispatched as 4 parallel Sonnet-high-effort Orca workers (`run_53baecf156d7`), each
in an isolated top-level worktree — avoids the real file-conflict risk of 3 backend tasks
touching `main.py` and 4 frontend tasks touching `e2e/tests/planned.spec.ts` by giving each
worker its own working tree rather than serializing. No AI attribution baked into every task
spec; PRs held unmerged per standing preference. Wave 2 (#208/#211/#213) created as
dependency-linked tasks, not yet dispatched — waiting on each backend counterpart's PR to be
merged before starting the frontend half.
2026-09-13 | wave 1 complete — all 4 workers reported `worker_done` (succeeded), each PR reviewed
against its own scope before release: #207 → PR #216 (also updated 2 pre-existing `test_metrics.py`
assertions that hard-pinned `/dashboard`'s old shape — additive-only, disclosed in the PR body,
nothing weakened); #209 → PR #217 (CI green including `e2e`); #210 → PR #215 (evidence: real
seeded customer, cross-tenant/unknown-id 404 both confirmed); #212 → PR #218 (wired `notify()`
into `transition()`/cadence/qbo/gmail as scoped; nylas.py correctly left unwired — no existing
error-recorder to hook, confirmed live rather than inventing one; also fixed a real
teardown-ordering bug the new FK surfaced in 4 unrelated test fixtures, confirmed live and
disclosed in the PR). All 4 PRs non-draft, unmerged, awaiting human review/merge. Wave 2
(#208/#211/#213) stays queued until #207/#210/#212 are actually merged.
2026-09-13 | wave 1 merged — CI-checked first: all 4 PRs' own targeted specs passed
(`disputes.spec.ts` full, `planned.spec.ts:67` for #209); the one `e2e` failure common to all 4
(`services.spec.ts:77`, `qbo must be connected for the dev tenant`) is a pre-existing
CI-sandbox gap unrelated to any of the 4 changes, left for separate handling. Merged in order
#216(#207)→#215(#210)→#217(#209)→#218(#212); #218 hit a real merge conflict in `main.py`'s
import block (both #207 and #212 added a new import on the same line) since 3 backend PRs landed
into the same file — resolved by hand in the worktree, reran the full backend suite (441 passed)
before pushing and merging. Dispatched wave 2 (#208/#211/#213) as 3 Codex workers per updated
preference (wave 1 used Sonnet-high-effort; wave 2 onward uses Codex), each a fresh top-level
worktree off the now-updated `main`.
2026-09-13 | wave 2 complete, with a real gotcha caught along the way — all 3 Codex workers
(#208/#211/#213) initially self-reported `worker_done: succeeded` while their own summaries
admitted the real e2e run never happened and no PR was opened, because new Orca worktrees don't
inherit the main worktree's Doppler project/config link (Doppler's scope is bound to an absolute
path, not the repo) — so `CLERK_PUBLISHABLE_KEY` etc. were unavailable in each fresh worktree.
Caught by validating each `worker_done` against its issue's actual acceptance criteria instead of
trusting the outcome label. Fixed by running `doppler setup --project keptcash --config dev
--no-interactive` in each of the 3 worktrees, confirmed live (`doppler run -- printenv
NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` returned a real key), then re-dispatched a follow-up task on
each worker's *same terminal* (`worker-start --spec ... --terminal <handle> --worktree id:...`,
since a completed Task can't be re-started directly) with explicit instructions to actually
finish. All 3 came back genuinely done this time: #208 → PR #219, #211 → PR #221 (also caught its
own port conflict and self-isolated onto 8101/independent ports), #213 → PR #220 (also self-fixed
credentials and isolated onto 8100/3100). All non-draft, evidence embedded, scoped to their
target files, not merged. #202's full 7-sub-issue split (#207-213) now has all 7 PRs open:
#216(#207), #215(#210), #217(#209), #218(#212), #219(#208), #221(#211), #220(#213) — 4 already
merged (#207/#209/#210/#212), 3 awaiting review (#208/#211/#213).
2026-09-13 | #202 fully closed — CI-checked all 3 remaining PRs first: each PR's own targeted
`planned.spec.ts` line passed for real (#219→line 53, #221→line 25, #220→line 80); the only `e2e`
failure on all three is the same pre-existing `services.spec.ts:77` QBO-sandbox gap from wave 1,
unrelated to any of these changes. One real defect caught before merging: PR #220's body
referenced 3 evidence screenshots via `pr-evidence` release URLs that were never actually
uploaded (confirmed 404 via authenticated `gh`, not just the private-repo curl false-negative) —
the local files existed, the worker just never ran the upload. Fixed by uploading them directly
and re-confirming via `gh release download`. Merged #219/#220/#221 (squash, no conflicts this
time — unlike #218's, since none of the three touch the same file). #211 and #212 didn't
auto-close (their PR bodies referenced the issue without a `Closes #` keyword) — closed both
manually with resolution comments. Closed parent #202 with a summary linking all 7 PRs. All 4
planned v1 surfaces (dashboard live KPIs, flag-dispute UI, customer detail, in-app notifications)
are now built, merged, and live on `main`. This domain is back to zero open issues of its own.
