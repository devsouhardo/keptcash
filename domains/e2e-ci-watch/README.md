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
Bucket A (5 tests failing identically on every run) is filed as issue #163 (parent) with sub-issues
#164 (auth deep-link, high), #165 (webhook 500, high), #166 (KPI tile, high), #167 (aria-current,
low), #168 (Nylas input, low). Bucket B (3 CI-environment gaps) is filed as #169 (parent) with
sub-issues #170 (missing QBO secrets window, high), #171 (stale QBO refresh token, medium), #172
(Gemini billing empty, medium). Bucket C (2 of the always-skipped tests — the 2 not already covered
by #171) is filed as #173 (parent) with sub-issues #174 (Nylas mailbox, medium) and #175 (Gmail
sandbox, medium). Separately, the `Acceptance (§17)` nightly workflow (a different workflow, same
domain) failed its first non-trivial run over a Vertex AI/`GCP_SA_KEY` dependency neither job
actually needed — root-caused, fixed by dropping Vertex entirely in favor of `GEMINI_API_KEY`
(already used everywhere else in this repo), verified live, and #176/#177/#178 all closed via
PR #179 (open, not yet merged) — see [[acceptance-yml-gcp-auth-gap]]. Next: pick up the
high-priority sub-issues from buckets A/B/C, and get #179 merged.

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
- [ ] Get PR #179 reviewed + merged
- [ ] Re-run `e2e` on current `main` once #163/#169/#173 land, to confirm bucket A/B are actually
      fixed (last confirmed-red run was #258)
- [ ] After #179 merges, watch the next scheduled `Acceptance (§17)` nightly run to confirm it stays
      green outside a manual dispatch too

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
