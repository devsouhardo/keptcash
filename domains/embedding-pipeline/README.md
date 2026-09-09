---
kind: domain
domain: embedding-pipeline
status: active
goal: every uploaded document finishes embedding — the pgai vectorizer queue drains, and when it stops draining the cause is known within one run
cadence: manual, CI-red-driven (run whenever rag.spec.ts or the vectorizer queue goes red)
---

# embedding-pipeline — the pgai vectorizer queue drains

The pgai vectorizer embeds every uploaded document; this loop owns whether that queue actually
drains. Consumes a red `rag.spec.ts`, a growing vectorizer backlog, and the worker's own logs;
produces a root cause plus a fix, or a signal when the fix isn't ours to make.

## Current focus

#172 is root-caused and fixed: two independent causes, both fixes on branch
chore/172-gemini-embeddings-billing. Migration 0015 fixed the dimension mismatch
(`test_vectorizer.py` green on a clean db); `ci.yml`'s `e2e` job now also starts the `vectorizer`
service (it previously started only `db`) with `GEMINI_API_KEY` in the required-secrets
preflight. CI run 34348243389 confirms both: fully green, `rag.spec.ts:27` passes in 7.4s (was
timing out at 180s). PR #187 is open and ready for review/merge.

## Backlog

- [x] #172 — confirmed green in CI (run 34348243389, both fixes in place: migration 0015 +
      `ci.yml` starting the `vectorizer` service); closes when PR #187 merges
- [x] `scripts/dev-local.sh`'s comment said the vectorizer needs `OPENAI_API_KEY`; it needs
      `GEMINI_API_KEY` — corrected here
- [ ] The checked-out `.env` is a Doppler template (`${{vault...}}`), so a raw `docker compose`
      fails to parse it — needs `doppler run` plus `--env-file /dev/null`
- [ ] `e2e/tests/services.spec.ts:72` only asserts the pgai schema is installed, not that a worker
      is running — that gap is exactly why the missing-`vectorizer`-service bug hid this long;
      worth a stronger assertion later

## Evidence & analysis

[[e2e-suite-red-since-252]]

## Metrics

`metrics/` — queue depth / time-to-drain, collector TBD.

## Timeline

2026-09-09 | test run — probed the live Gemini key from Doppler (`gemini-embedding-001:embedContent`
returned HTTP 200, dev and prd hold the same key): billing is NOT empty, so #172's premise is
disproved. Then ran `backend/tests/test_vectorizer.py` against the real pgai worker image, which
aborted with `expected 1536 dimensions, not 3072` — 0014 passed 1536 to pgai as the column size
only, never to the API. Fixed with migration 0015 (`extra_options => {"dimensions": 1536}`); the
test passes on a freshly recreated database.
2026-09-09 | test run — migration 0015 alone did not turn CI green. CI run 34339264263, pushed
after the fix, still failed `rag.spec.ts:27` with the identical `pending: 2` then `pending: 3`.
Cause: `.github/workflows/ci.yml`'s `e2e` job "Start Postgres" step ran
`docker compose up -d db` — the `db` service alone — so the `vectorizer` service never started in
CI at all, and no worker existed to drain the queue regardless of how it was configured.
`tests/services.spec.ts:72` passed throughout because it only asserts the pgai schema is
installed, not that a worker is running, which is why this hid for so long. Fixed on the branch:
the step now starts `db`, waits for health, then starts `vectorizer` with `GEMINI_API_KEY`, and
that secret was added to the job's required-secrets preflight. Reproduced the exact CI step
sequence locally against the compose `vectorizer` service (migrate, insert a document, watch
`ai.vectorizer_status`): the queue drained to 0 within ~5s and wrote 2 chunks at 1536 dims. CI
has not yet been re-run with this fix.
2026-09-09 | CI confirmed green — run 34348243389 on this branch is fully green across all five
jobs (e2e, backend, frontend, evals, e2e-typecheck; e2e: 91 passed, 6 skipped, 27m59s).
`rag.spec.ts:27` (`✓ 84 tests/rag.spec.ts:27:7 › documents → chunks → retrieval › an uploaded PO
is embedded automatically and surfaces as retrieved evidence on its customer's dispute`) passes
in 7.4s, down from burning the full 180s timeout twice. The string `pending:` appears zero times
in the whole job log — the queue drains instead of growing. The log confirms the new step ran
`docker compose up -d vectorizer` with `GEMINI_API_KEY` present. Both fixes were needed: the
intermediate run 34339264263 had migration 0015 alone and still failed, proving neither fix was
sufficient by itself. Run: https://github.com/ledgercross-team/ai-cash-recovery/actions/runs/34348243389
