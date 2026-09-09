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
(Gemini billing empty, medium). Bucket C (2 of the always-skipped tests — the 2 not already covered
by #171) is filed as #173 (parent) with sub-issues #174 (Nylas mailbox, medium) and #175 (Gmail
sandbox, medium). Separately, the `Acceptance (§17)` nightly workflow (a different workflow, same
domain) failed its first non-trivial run over a Vertex AI/`GCP_SA_KEY` dependency neither job
actually needed — root-caused, fixed by dropping Vertex entirely in favor of `GEMINI_API_KEY`
(already used everywhere else in this repo), verified live, and #176/#177/#178 all closed via
PR #179 (merged) — see [[acceptance-yml-gcp-auth-gap]]. Next: pick up bucket B (#169-172) and
bucket C (#173-175).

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
- [ ] Re-run `e2e` on current `main` once #169/#173 also land, to confirm bucket B is actually fixed
      too (bucket A is now confirmed per-PR in real CI; last full-suite-on-main red run was #258)
- [ ] Watch the next scheduled `Acceptance (§17)` nightly run to confirm it stays green outside a
      manual dispatch too (PR #179 merged 2026-09-09)
- [ ] `ci-secrets` (new sibling loop, opened by PR #181/#170) fixed the QBO-secrets-missing bucket-B
      symptom with a fail-fast preflight; its own backlog (Doppler→GH-Actions auto-sync cutover) is
      out of scope here but worth tracking from this domain too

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
