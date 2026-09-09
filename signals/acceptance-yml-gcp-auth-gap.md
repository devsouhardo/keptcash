---
kind: signal
category: observation
frequency: 1
sources:
  - https://github.com/ledgercross-team/ai-cash-recovery/actions/runs/34325096336
domain: [e2e-ci-watch]
status: closed
---

`Acceptance (§17)` — the nightly cron run of `e2e/tests/acceptance.spec.ts` against the real QBO
sandbox + Gmail test mailbox — failed for the first time on run #3 (2026-09-09T07:40:57Z), and will
fail identically on every future run until fixed. Two independent gaps, not one:

**1. `GCP_SA_KEY` isn't set as a repo secret at all.** Confirmed via `gh secret list` — 43 other
secrets exist, this one doesn't. `acceptance.yml`'s `Run google-github-actions/auth@v2` step needs
it as `credentials_json` (for Vertex AI/Gemini) and hard-errored:
```
google-github-actions/auth failed with: the GitHub Action workflow must specify exactly one of
"workload_identity_provider" or "credentials_json"!
```
Everything downstream (Postgres, api/worker, web, the actual §17 spec) was skipped as a
consequence — the test itself never ran.

**2. `acceptance.yml` has no guard for a missing `GCP_SA_KEY`, unlike `ci.yml`.** `ci.yml`'s
`evals` job does this correctly: `HAS_GCP_SA_KEY: ${{ secrets.GCP_SA_KEY != '' }}` gates its
Google-auth step, so a missing key neutral-skips with a `::notice::`. `acceptance.yml` copies the
same auth step but only gates it on `HAS_SANDBOX_SECRETS` (the QBO/Gmail refresh tokens) — there's
no equivalent check for `GCP_SA_KEY` itself. So the moment sandbox secrets are present, the
workflow always attempts Google auth and hard-fails the whole job if the key's missing, instead of
skipping cleanly.

**Why this only surfaced now:** runs #1 (2026-09-07) and #2 (2026-09-08) both "passed" trivially —
`HAS_SANDBOX_SECRETS` was false (no `E2E_QBO_REFRESH_TOKEN` yet), so the job's entire body skipped
from the first gate, never reaching the Google-auth step. `E2E_QBO_REFRESH_TOKEN` was set/updated
at `2026-09-09T03:46:37Z` (almost certainly someone acting on #171), right before this nightly run
— the first time `HAS_SANDBOX_SECRETS` ever evaluated true, so the first time this run has ever
reached the step that's been broken (missing the key) the whole time.

Tracked as issue #176 (parent) with sub-issues #177 (add the secret) and #178 (add the missing
guard, code fix). **All three closed** — see "Root cause, one level deeper" below; the fix was
neither of the two things originally filed.

## Root cause, one level deeper — neither sub-issue as scoped, closed via removal instead

A follow-up question ("does it need the Vertex key or the AI Studio key?") led to actually reading
`backend/app/ai/llm.py::_client()`, and it turns out `GCP_SA_KEY`/Vertex was never functionally
necessary for either job:

- `_client()` checks `GEMINI_API_KEY` first and routes to the Gemini Developer API (AI Studio)
  whenever it's set — the code's own comment calls this an "escape hatch" — falling back to Vertex
  only if it isn't. **Production already runs on that escape hatch exclusively**:
  `docs/DEPLOY.md` — "the VPS has no GCP identity and the org forbids service-account keys, so set
  `GEMINI_API_KEY`."
- Embeddings (the pgai vectorizer, `migrations/0014_gemini_embeddings.sql`'s
  `ai.embedding_litellm(..., api_key_name => 'GEMINI_API_KEY')`; and `retrieve.py`, which posts
  directly to `generativelanguage.googleapis.com`) have **no Vertex path implemented anywhere in
  this repo** — both are hardcoded to the Developer API via `GEMINI_API_KEY`, unconditionally.

So neither #177 (add the Vertex secret) nor #178 (guard its absence) was the right fix — both would
have kept a second, redundant credential alive for a code path production doesn't use and
embeddings can't use at all. **PR #179** instead drops `google-github-actions/auth@v2` and
`GOOGLE_CLOUD_PROJECT`/`GOOGLE_CLOUD_LOCATION` from both `acceptance.yml` and `ci.yml`'s `evals`
job, switching both to `GEMINI_API_KEY` — the same pattern `ci.yml`'s `e2e` job already used
successfully.

**Verified live**, not just by diff: `acceptance.yml` manually dispatched on the fix branch —
https://github.com/ledgercross-team/ai-cash-recovery/actions/runs/34329196965 — every step green,
including "Run §17 acceptance spec" for the first time ever (the Google-auth step no longer exists
in the run). The spec itself now runs and skips loudly on the job's own already-documented, separate
limitation (no live QBO/Gmail integration connected for this fresh-boot job's dev tenant — called
out in the workflow's own header comment, unrelated to this fix). The `evals` job's own change
wasn't independently re-triggered (PR-only, gated on AI-path changes this PR doesn't make), but it's
the identical pattern proven live twice over elsewhere.

## Timeline
2026-09-09 | first sighting — run #3 is `acceptance.yml`'s first non-trivial run (sandbox secrets
finally present) and the first to hit this pipeline gap. Filed #176/#177/#178.
2026-09-09 | root-caused one level deeper (why Vertex at all?) and fixed by removing the dependency
instead of the originally-filed secret/guard. PR #179 opened, verified live (see above), all three
issues closed with updates explaining the actual resolution. PR not yet merged.
