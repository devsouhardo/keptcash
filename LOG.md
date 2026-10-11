# Work log

Append-only journal of finished work bulks, so anyone (human or agent) can catch up fast.
Newest at the BOTTOM. Append an entry whenever a bulk of work wraps (ideally right before
the commit that ships it). Keep entries SHORT: header line + What + Refs, nothing else.

**Entry grammar** (strict, one header line per entry):
```
## YYYY-MM-DD · Short title · #tag1 #tag2
What: 1-2 lines, outcome first.
Refs: [doc](path) (new|updated), repo PR/commit links.
```

**Tags** (reuse before inventing): add your own as loops emerge, e.g.
#analysis #product #content #infra #skill #research #ops #revenue #growth

**Retrieval recipes** (macOS; entry headers always start `## 20`):
```bash
# index of all entries (one line each)
grep '^## 20' LOG.md
# last 5 entries, full
tail -r LOG.md | awk '{print} /^## 20/{c++; if(c==5) exit}' | tail -r
# all entries about a topic
awk '/^## 20/{p=/#product/} p' LOG.md
# entries from a month
awk '/^## 20/{p=/^## 2026-06/} p' LOG.md
```

---

## 2026-09-01 · foundation-chain loop created + first run · #ops #infra
What: Set up the knowledge-base substrate (ARCHITECTURE.md, LOG.md, signals/, domains/) and the
`foundation-chain` loop, which ships the backend dependency chain (#1,#2,#42,#43,#5,#7,#6) that
unblocks issue #44 (QBO sync). First run dispatched a Sonnet/high worker via Orca
`/orchestration` for issue #1 (migrations runner); it opened real PR #68, but PR #68's `e2e` CI
check failed and the user paused merging pending investigation.
Refs: domains/foundation-chain/README.md (new), https://github.com/ledgercross-team/ai-cash-recovery/pull/68.

## 2026-09-01 · foundation-chain complete: issue #44 unblocked · #ops #infra
What: Landed the full backend dependency chain #1→#2→#42→#43→#5→#7→#6 (PRs #68-#74) via
Codex workers dispatched through Orca `/orchestration`, each independently re-verified against a
real Postgres and merged before the next started. Issue #44 (QBO sync) is now unblocked. Filed
[[ci-uv-cache-prune-flake]] as a recurring CI-infra signal found along the way.
Refs: domains/foundation-chain/README.md (updated), signals/ci-uv-cache-prune-flake.md (new),
https://github.com/ledgercross-team/ai-cash-recovery/pull/69, .../pull/70, .../pull/71,
.../pull/72, .../pull/73, .../pull/74.

## 2026-09-01 · frontend-auth loop: #11 shipped, fixed a live-401 auth bug · #ops #infra #security
What: New `frontend-auth` loop shipped #11 (Clerk app shell + sign-in, PR #76, ready for
review) after clearing five real blockers (Clerk dashboard config x4, one genuine backend bug).
The bug: `backend/app/auth.py` expected flat `org_id`/`org_role` JWT claims, but Clerk's real
default token nests them under `o: {id, rol}` — every authenticated request against a real
Clerk instance had been silently 401ing since #42 merged, invisible because tests mocked the
old shape. Fixed with a TDD regression test, pushed straight to main (commit 49991f8).
Refs: domains/frontend-auth/README.md (new), backend/app/auth.py (fixed, commit 49991f8),
https://github.com/ledgercross-team/ai-cash-recovery/pull/76.

## 2026-09-01 · #11 + #4 merged, CI actually works now, QBO OAuth handed to user · #ops #infra
What: Merged PR #76 (#11) and PR #77 (#4, dispatched to a Sonnet/high orchestration worker,
independently re-verified 6/6 before merge). Both were blocked on CI, not code: this repo had
zero GitHub Actions secrets configured at all (Clerk keys, seed password) and the e2e job never
applied migrations or seeded dev users — root-caused via a temporary diagnostics step after two
wrong guesses, fixed by wiring in secrets from Doppler and adding migrate/seed steps to
`.github/workflows/ci.yml`. CI is fully green for the first time this session. Got #44's QBO
OAuth flow to a real `appcenter.intuit.com` authorize URL (no frontend button exists yet — filed
a CORS gap on #14) and handed it to the user: typing an Intuit account password isn't something
the agent does regardless of instruction.
Refs: domains/frontend-auth/README.md (updated), domains/foundation-chain/README.md (updated),
https://github.com/ledgercross-team/ai-cash-recovery/pull/76,
https://github.com/ledgercross-team/ai-cash-recovery/pull/77,
https://github.com/ledgercross-team/ai-cash-recovery/issues/14#issuecomment-5494297759.

## 2026-09-02 · #44 QBO sync proven against the real sandbox; #11/#4 closed out · #ops #integrations
What: Merged PR #75 (#44) after driving the first real QuickBooks sandbox sync end to end — the
live run exposed a bug all 7 unit tests missed: `qbo_sync` sent no `Accept` header, so QBO's
`/query` endpoint replied in XML and every request died in `json.loads`; `httpx.MockTransport`
returns JSON regardless of headers, so the fixtures were green while the live path was fully
broken. Fixed with a TDD regression test; 29 customers / 31 invoices then landed, idempotent on a
second run. The real blocker to connecting was never QBO credentials (they were set) but an empty
`APP_ENCRYPTION_KEY` in Doppler — corrected in the loop notes. Also closed #11/#4 (merged but left
open) and fixed two things left broken on `main`: the `mac` job's e2e typecheck (missing
`skipLibCheck`) and a stale `uv.lock` missing `cryptography`.
Refs: domains/frontend-auth/README.md (updated), evidence/issue-44-live-sync.md,
https://github.com/ledgercross-team/ai-cash-recovery/pull/75, .../issues/11, .../issues/4.

## 2026-09-02 · qbo-sync loop created + first run · #ops #integrations
What: Split the QBO data pipeline out of [[foundation-chain]] (whose backend-foundation charter is
complete) into a `qbo-sync` loop owning #45 and the rest of #8. Its first run — a live probe of the
sandbox for Payments/CreditMemos — found the connected integration and all 29/31 synced rows from
#44 had vanished, and root-caused it: `backend/tests/test_migrate.py`'s autouse fixture runs
`drop schema public cascade` on the shared dev `DATABASE_URL`, so any full `uv run pytest` wipes
the dev database including the encrypted QBO OAuth tokens. Filed [[pytest-drops-dev-database]];
it directly threatens #45's live-sandbox acceptance criterion.
Refs: domains/qbo-sync/README.md (new), signals/pytest-drops-dev-database.md (new),
domains/foundation-chain/README.md (updated).

## 2026-09-02 · #45 shipped — QBO payments/credit memos proven live; dev-db wipe fixed · #integrations #ops
What: Landed PR #78 (dedicated test database — the suite had been dropping the dev schema, wiping
seeded users and the encrypted QBO tokens on every run) so live evidence could survive, then built
#45 TDD-first: Payments + CreditMemos delta sync, `sync_health` with verbatim `last_error`, and
`POST /integrations/qbo/sync` (manager+). PR #79 open and green — live sandbox landed 29 customers
/ 31 invoices / 16 payments / 1 credit note, idempotent across two runs, 0 matched and 16/16
carrying QBO's `LinkedTxn` for the matcher (#31). Flagged two necessary out-of-list changes rather
than making them silently: migration 0005 adds `payments.payload`, which neither the baseline
schema nor `docs/schema.sql` provided.
Refs: domains/qbo-sync/README.md (updated), signals/pytest-drops-dev-database.md (actioned),
evidence/issue-45-live-sync.md, https://github.com/ledgercross-team/ai-cash-recovery/pull/79,
.../pull/78.

## 2026-09-02 · closed the CI and spec-drift gaps behind #8 · #ops #infra
What: PR #80 fixed three non-code gaps that had each let a real problem through: `ci.yml` never
typechecked `e2e/` and `mac.yml` only runs on push-to-main, so an e2e type error could not fail a
PR (how #77 merged red) — added a stack-free `e2e-typecheck` job, verified it gates by injecting a
deliberate type error; `APP_ENCRYPTION_KEY` existed nowhere in Actions so no QBO path was
CI-reachable — set as a repo secret using a freshly generated key, not the local dev one; and
`docs/schema.sql` lacked `payments.payload` that migration 0005 added, so the spec of record and
the migrations disagreed.
Refs: domains/qbo-sync/README.md (updated),
https://github.com/ledgercross-team/ai-cash-recovery/pull/80.

## 2026-09-02 · #16 shipped — collection case state machine + DB guard · #engine #backend
What: Opened the [[l2-case-engine]] loop for M2. `app/engine/state.py` transcribes planning pack
§10 as one `(state, event) → state` dict with a 13-event enum; `transition()` locks the row,
moves it, audits before/after. Migration 0006 adds a trigger that rejects any state UPDATE not
made inside `transition()` — proven against the dev db as superuser. 38 tests cover every edge.
Refs: domains/l2-case-engine/README.md (new), evidence/issue-16-state-guard.txt.

## 2026-09-02 · #17 shipped — case opener + GET /cases · #engine #backend
What: Overdue invoices now become cases automatically: recurring `open_cases` worker job opens
NEW → DIAGNOSING once per invoice (unique on invoice_id), honours `tenants.settings.min_days_overdue`,
skips customers with an open dispute (noted in sync_health), and queues `diagnose_case` for #19.
`GET /cases` is the priority work queue with per-state counts; `GET /cases/{id}` the detail.
Refs: domains/l2-case-engine/README.md (updated), evidence/issue-17-cases-api.txt.
## 2026-09-02 · #18 shipped — LLM provider abstraction · #ai #backend
What: One `complete(task, system, user, json_schema?)` on the official `anthropic` SDK, task→model
routing via env, schema-validated JSON output, one retry on 429/5xx, `quote_untrusted()` for customer
text, versioned prompt files. Fake-transport tests only; live smoke waits on an API key in Doppler.
Refs: domains/l2-case-engine/README.md (updated).

## 2026-09-02 · #48 shipped — rule-based blocker diagnosis · #ai #engine
What: `diagnose_case` handler: SQL features → ordered rules (missing_po, wrong_contact, billing_error,
forgetfulness) → blocker + confidence + evidence refs that must resolve to real rows, a heuristic
RiskScore row every time, `draft_email` queued on a hit, `diagnose_case_llm` on a miss. No LLM.
Refs: domains/l2-case-engine/README.md (updated), evidence/issue-48-rule-diagnosis.txt.

## 2026-09-02 · #50 shipped — grounding hard-fail checker · #ai #engine
What: Pure `check(draft, facts)` that extracts amounts, dates, invoice refs, percents and bare digits
from a draft, normalises them, and reports every token that does not trace to a fact value. No
warnings, no deps. Number-words are deliberately not extracted (documented in the module).
Refs: domains/l2-case-engine/README.md (updated), evidence/issue-50-grounding.txt.

## 2026-09-02 · #49 shipped — LLM fallback diagnosis + agent_runs · #ai #engine
What: Ambiguous cases now go to `Task.DIAGNOSIS` with the ledger facts and customer text quoted as
untrusted data; schema-validated output, retry-then-escalate, tenant confidence floor, evidence from
features only, and a full `agent_runs` + `agent_actions` trace with a cost estimate per run. #19 parent
is complete once this merges. Live evidence still waits on an `ANTHROPIC_API_KEY` in Doppler.
Refs: domains/l2-case-engine/README.md (updated), evidence/issue-49-llm-diagnosis.txt.

## 2026-09-03 · #51 shipped — grounded draft pipeline · #ai #engine
What: `draft_email` handler writes the collection email around ledger facts with the per-blocker
template, runs the hard-fail grounding checker, retries once with the violations, escalates otherwise,
and on a pass stores the draft and moves the case to AWAITING_APPROVAL. Every run is an `agent_runs`
row. Live evidence waits on the API key.
Refs: domains/l2-case-engine/README.md (updated), evidence/issue-51-draft-pipeline.txt.
## 2026-09-03 · #22 shipped — case queue + case detail screens · #frontend #engine
What: `/cases` (state tabs with counts, oldest-largest table, next-action column) and `/cases/[id]`
(fields, diagnosed blocker with plain-text confidence, evidence refs as links a human can click to verify,
draft/sent email, thread placeholder). Built from the mock variants Siam picked (Q-A, D-A). e2e clicks an
evidence link and asserts it lands on the invoice. Also: #101 landed the queue `run_at` fix, so the local
backend suite is fully green (174) for the first time on Linux; #19 parent closed.
Refs: domains/l2-case-engine/README.md (updated), evidence/issue-22-*.png.

## 2026-09-03 · #21 shipped — approval queue APIs (the human-send gate) · #backend #engine
What: approve-send stores what the human actually sent (edited or not), records the decision + edit
diff, queues `send_email` and moves the case to CONTACTED; reject-draft stores the reason and sends the
case back to diagnosis. Idempotency-Key replays return the original result. Proven live with an authed
staff session on the dev stack.
Refs: domains/l2-case-engine/README.md (updated), evidence/issue-21-approval-api.txt.

## 2026-09-03 · #23 shipped — approval queue UI, the human clicks send · #frontend #engine
What: `/approvals` lists drafts waiting, opens each in an editor with the ledger facts and evidence
beside it, and sends the (possibly edited) text or rejects with a reason via a server action. e2e proves
the edit lands in `sent_body` and the case moves to CONTACTED. Found and filed: the API has no CORS, so
browser-side writes (incl. M1's Sync now) fail — [[api-has-no-cors-browser-writes-fail]]. M2 epic done.
Refs: domains/l2-case-engine/README.md (updated), signals/api-has-no-cors-browser-writes-fail.md (new),
evidence/issue-23-approvals*.png.

## 2026-09-03 · LLM provider switched to Gemini on Vertex AI · #ai #infra
What: `backend/app/ai/llm.py` re-implemented on the official `google-genai` SDK; same `complete()`
contract, same tests (206 green on a fake Vertex transport), model defaults gemini-3.8-flash /
gemini-3.5-flash-lite, Doppler + `.env.example` + SETUP + planning pack updated, Anthropic dependency
removed. Live smoke blocked by a billing hold on the GCP billing account, not by code.
Refs: domains/l2-case-engine/README.md (updated).

## 2026-09-06 · l3-conversation-engine loop created + first run · #ops #engine
What: new loop for M3 (epic #40: send, classify, promises), successor to the now-closed
[[l2-case-engine]]. First run: dispatched #52 (Gmail send handler + throttle, part 1 of tracking
parent #24) to a Claude Sonnet high-effort worker via `/orchestration` in worktree
`issue-52-gmail-send`; #53 and #25 queued to follow sequentially. Result pending.
Refs: domains/l3-conversation-engine/README.md (new).

## 2026-09-06 · GitHub Actions billing fixed; #24 (#52+#53) and #25 shipped and merged · #backend #integrations #infra
What: M3's Gmail plumbing landed — three Claude Sonnet high-effort `/orchestration` workers, one
per (sub-)issue, each independently reran and reviewed by the coordinator before merging. #52
(PR #110): `send_email` handler, hard billing-contact guard, audit-log-counted per-domain
throttle. #53 (PR #111): `scan_bounces`, DSN-to-send matching, `contacts.bounced_at` +
`transition(ESCALATE)`, migration `0008` — closes #24. #25 (PR #112): `gmail_poll` reply
ingestion, HTML-safe text extraction, attachment rows, enqueues `classify_reply` for #26. All
three: TDD red→green, live-proven against the real dev-local Postgres (not just fixtures), CI
green. While checking #52's CI, found the account-level **GitHub Actions billing block is
resolved** (previously every job failed instantly; a rerun on PR #110 went fully green). Found
and filed a real gap: QBO sync never populates `contacts`, so no case can pass any contact-based
logic on real synced data — [[contacts-table-never-populated]]. Next up, #26, needs a live LLM
call and is still blocked by the separate GCP billing hold on Vertex AI.
Refs: domains/l3-conversation-engine/README.md (updated), domains/l2-case-engine/README.md (updated),
signals/contacts-table-never-populated.md (new), PRs #110, #111, #112.

## 2026-09-06 · #113 shipped — QBO customer email now syncs into `contacts`; GCP billing hold also resolved · #backend #integrations #infra
What: filed and dispatched #113 to a Claude Sonnet high-effort `/orchestration` worker;
`qbo_sync.py`'s `_upsert_contact` now writes a billing `contacts` row from QBO's
`PrimaryEmailAddr` (unique constraint, migration `0009`, never clears a real `bounced_at`),
closing [[contacts-table-never-populated]] — live-proven against the real dev-local Postgres, CI
green, PR #114 merged after independent verification. Separately: confirmed the GCP billing hold
on `ledgercross-billing` blocking live Vertex AI calls is **also** resolved (direct live call to
`gemini-3.5-flash-lite` succeeded) — mirrors the GitHub Actions surprise from earlier this
session. The remaining gap is credential setup, not billing: this machine has no Application
Default Credentials, so `backend/app/ai/llm.py` still can't authenticate locally until someone
runs `gcloud auth application-default login`.
Refs: domains/qbo-sync/README.md (updated), domains/l2-case-engine/README.md (updated),
signals/contacts-table-never-populated.md (resolved), PR #114.

## 2026-09-06 · Doppler audit: config was fine, "no e2e credentials" was a false alarm · #infra
What: audited every Doppler secret in `keptcash`/`dev`. Deleted `ANTHROPIC_API_KEY` (empty, unused
since the Gemini/Vertex swap, not in `.env.example`). `OPENAI_API_KEY` stays empty on purpose
(reserved for #33's embeddings). Found the real story behind every "no Doppler/.env credentials"
claim in this session's PRs (#110-#112, #114): `e2e`'s `pnpm test` is a bare `playwright test`,
never wrapped in `doppler run --`, so workers running it directly got a false negative. Ran
`doppler run -- pnpm exec playwright test` for real: 11/11 non-sandbox e2e tests green, plus the
backend's own `RUN_LIVE=1 pytest -m live` smoke test green — both for the first time. One real gap
remains: `CLERK_WEBHOOK_SECRET` is genuinely empty and used by `/webhooks/clerk`; it can only come
from configuring a webhook in the Clerk Dashboard, not something fillable from here.
Refs: domains/l3-conversation-engine/README.md (updated, corrects the false-blocker claim).

## 2026-09-06 · Reply classification + routing (#26, split #54/#55) merged · #ai
What: #54 (`classify_reply` — 11-label schema, `quote_untrusted` quoting, retry-then-UNKNOWN
fallback, communication/agent_runs storage) and #55 (`route_reply` — the label table as data,
confidence-floor fail-closed, transitions, cadence markers, downstream enqueues) both dispatched
via `/orchestration` to Codex workers, each with an infra hiccup recovered without losing worker
state: #54's session/account expired mid-task (wedged CLI prompt, recovered via `worker-abandon` +
a replacement worker reusing the same worktree/staged files); #55's first launch blocked on a
stale Codex CLI update prompt (root-caused, fixed via `brew upgrade --cask codex`, retried clean).
Both workers independently caught real TDD/scope gaps and asked before proceeding rather than
guessing; both answers were checked against the actual schema/state machine/registered jobs before
confirming. Both PRs independently re-verified (file scope, no AI attribution, all CI green, real
observed TDD red→green, live proof against the running stack) before merging. The anticipated
shared `backend/app/worker.py` registration conflict between the two PRs materialized on merging
#116 second; resolved via rebase (kept both handler entries), reran the full suite, waited for
fresh CI, then merged. **PR #115 and PR #116 both merged to `main` on explicit user go-ahead**;
issues #54, #55, and parent #26 all closed. Worktrees and branches cleaned up.
Refs: domains/l3-conversation-engine/README.md (updated), PR #115 (merged), PR #116 (merged).

## 2026-09-06 · Promise recording + watcher (#27, split #56/#57) merged · #ai
What: #56 (`record_promise` — validates the LLM-extracted promise payload as untrusted input
against invoice balance and `max_promise_days`, valid promises supersede + move the case to
PROMISE_TO_PAY, invalid ones escalate with one of 5 distinct audited reasons) and #57
(`watch_promises` + `mark_promise_kept` — the daily break-count ladder: BROKEN -> retry once ->
escalate to HUMAN_REVIEW, idempotent by construction) both dispatched via `/orchestration` to
**Claude Sonnet high-effort** workers (first non-Codex dispatch this loop has used, per explicit
user instruction). #57 deliberately branched off #56's own branch rather than `main`, since it
extends the exact same `promises.py` file #56 creates — confirmed the ancestor commit was present
before dispatching, using `worker-start --base-branch`. Both workers went beyond unit tests: each
manually seeded real rows in the dev-local Postgres and verified the full behavior (including the
open->broken->retry->escalate ladder and idempotent reruns) by reading real state back from the
database, not just asserting in-test. Both also self-reported real scope caveats honestly rather
than hiding them (#56: two unrelated pre-existing e2e flakes, proven pre-existing; #57: e2e
skipped for a no-UI/API change with a port conflict, clearly flagged). Both PRs independently
re-verified by the coordinator (file scope, no AI attribution, all CI checks green) before merging.
#117 merged first; #118 (originally based on #56's branch) needed a real rebase onto `main` plus a
base retarget, and since retargeting alone doesn't trigger this repo's CI, the coordinator
closed+reopened the PR to force a fresh green run before merging. Neither PR body used a `Closes
#N` keyword, so #56/#57/#27 didn't auto-close — closed manually with summaries.
**PR #117 (`a7de6b0`) and PR #118 (`615b32b`) both merged to `main` on explicit user go-ahead.**
Worktrees and branches cleaned up.
Refs: domains/l3-conversation-engine/README.md (updated), PR #117 (merged), PR #118 (merged).

## 2026-09-06 · Cadence scheduler + disputes (#28, #29), parallel Codex xhigh, one real bug found+fixed · #ai
What: #28 (`run_cadence` — tenant-configurable day-0/7/14/21/30/45 collection cadence, suspend on
reply/promise/dispute via a DB trigger, day-45 escalates) and #29 (`flag_dispute`/resolve-dispute —
dispute flag+resolve routes and job handler, side-by-side context prepared for a human, role-gated
resolve) dispatched in parallel to **Codex `gpt-5.6-luna` at xhigh effort** (per explicit user
instruction), each in an isolated worktree off latest `main`; their only overlap was the trivial
shared `worker.py` registration lines. #29's worker produced solid, schema-accurate work but hit a
local port-5433/Doppler conflict and explicitly punted the final commit/PR step to the coordinator
rather than fake the missing verification — the coordinator independently reran ruff+pytest (286
passed, matched), reviewed the diff, and opened **PR #120** itself. #28's worker self-opened **PR
#121**, but coordinator review caught a real correctness bug its own tests never exercised: every
email step re-anchors the cadence schedule to whenever the resulting follow-up is actually sent,
and nothing cancelled the *prior* anchor's still-pending future boundaries — proved this was live
(not hypothetical) with a new regression test simulating a genuine second send, which showed the
old anchor's day-30 boundary actually firing post-resend without a fix. Fixed directly on the PR
branch (reusing the previously-unused `cancelled` status value), pushed as a second commit, full
suite green (288 passed) with fresh CI, documented in a PR comment.
**PR #120 (`7327de2`) and PR #121 (`7e536a2`) both merged to `main` on explicit user go-ahead.**
#121 was rebased onto post-#120 `main` and its full suite (292 passed) rerun before merging even
though the shared `worker.py` edit happened to auto-merge without a textual conflict this time.
Issues #28 and #29 closed manually (neither PR used a `Closes #N` keyword). Worktrees and branches
cleaned up.
Refs: domains/l3-conversation-engine/README.md (updated), PR #120 (merged), PR #121 (merged).

## 2026-09-06 · l4-payments-rag-evals loop created + first run (#58/#59 shipped) · #ops #ai
What: M4 loop stood up; the prior session's verified #58 (exact auto-match) and #59 (manual match API) rebased, CI-proven and merged as PRs #119/#122, #31 closed; wave 1 of six independent M4 issues dispatched to parallel worktree workers.
Refs: domains/l4-payments-rag-evals/README.md (new), PR #119 (merged), PR #122 (merged).

## 2026-09-06 · Communications + disputes screens merged, M3 epic #40 fully closed (#30) · #ai
What: `/communications?case_id=` (thread: edited-outbound indicator, inbound classification +
confidence with low-confidence marking, bounce badges, attachments) and `/disputes` (open queue,
prepared side-by-side context, manager-only resolve form, staff read-only) built and independently
verified against the running app by a fresh verifier sub-agent — manager resolve moves the case to
CONTACTED (or HUMAN_REVIEW on escalate) and records the resolution; staff sees the same context
read-only and a direct resolve attempt 403s. Added the two read endpoints
(`GET /communications?case_id=`, `GET /disputes`/`GET /disputes/{id}`) the frontend's own contract
needed but #29 hadn't built. All 5 CI checks green; squash-merged on explicit user go-ahead.
**With #30 merged, epic #40 (M3: send → reply → classify → follow up) is fully closed.**
Refs: domains/l3-conversation-engine/README.md (updated), PR #135 (merged).

## 2026-09-07 · M4 built end to end; 18/20 closed, #37/#41 blocked on sandbox OAuth · #ai #ops
What: payments match + attribute (#31/#32), RAG (#33), screens (#34), evals + CI gate (#35), reconstruction test (#36), §17 acceptance spec + nightly (#37, unproven here), classifier v2 + grounding currency fix (#132/#133) — PRs #119-#138 all merged one at a time with CI green. Live §17 run needs QBO + Gmail sandbox connections a human must create.
Refs: domains/l4-payments-rag-evals/README.md (updated), issue #37 (human steps), epic #41.

## 2026-09-07 · Integration audit: NUL-byte 500, invoices↔cases wiring, e2e hygiene · #backend #e2e #frontend
What: psycopg DataError now answers 400 (was 500); /invoices carries the case's blocker/state and honours `state`; stub screen, queue aliases and 10 duplicated e2e helpers deleted; e2e serialised, seeding specs clean up, sessions refreshed; dev worker reloads via watchfiles.
Refs: PR fix/integration-audit.

## 2026-09-07 · Nylas mail provider (#140) · #integrations
What: Nylas as a third mailbox provider (own Gmail/Outlook via hosted OAuth, or a Nylas-hosted Agent Account), send/poll/webhook wired into the existing email loop with one shared inbound store; Integrations card. PRs #141, #142 merged. Needs a Nylas account before live use.
Refs: domains/l4-payments-rag-evals/README.md (updated), issue #140, docs/SETUP.md (NYLAS_* vars).

## 2026-09-07 · Live QBO sandbox e2e proven; Gmail live leg narrowed to one missing token · #e2e #ops
What: ran `qbo-sync.spec.ts` and `email-loop.spec.ts`/`acceptance.spec.ts` live on this machine —
QBO sync passed clean against the real connected Intuit sandbox (real counts, no error), closing
that half of epic #40's unmet Done bar; the Gmail/§17 legs still skip loudly but now only for a
missing `E2E_GMAIL_TEST_REFRESH_TOKEN` (plus `E2E_QBO_REFRESH_TOKEN` for §17), confirmed absent
from Doppler (`keptcash/dev`) via `doppler secrets --only-names`. No code changed.
Refs: domains/l3-conversation-engine/README.md (updated), domains/qbo-sync/README.md (updated).

## 2026-09-07 · Epic #40's live sandbox Done bar fully met; 2 real bugs found+fixed en route · #ai #e2e #backend
What: minted both remaining sandbox OAuth tokens (Gmail test mailbox, QBO sandbox company) and drove
`acceptance.spec.ts` (§17) to a genuine green run (13.7 min, all 8 steps, nothing mocked) after
finding and fixing three real, previously-undiscovered bugs the live run surfaced: (1) both live e2e
specs reused one Clerk token across multi-minute polls past its ~60s life — fixed to fetch fresh per
call; (2) `qbo_sync.py` read a `PONumber` field that doesn't exist on QBO's real Invoice entity, so
`po_reference` was always NULL on real data and the deterministic "missing_po" rule always won
before the LLM diagnosis path could run — fixed to read the real `CustomField` array; (3) the §17
fixture's zero-history test customer legitimately capped the LLM's diagnosis confidence at 0.5 vs
the 0.6 floor — fixed by seeding a prior settled invoice+payment. Backend suite 387 passed/4
skipped, ruff clean.
Refs: domains/l3-conversation-engine/README.md (updated), domains/qbo-sync/README.md (updated),
issue #143, PR #144.

## 2026-09-08 · crabbox + Daytona: one isolated full stack per agent · #ops #e2e
What: scaffolded the cloud-box harness so parallel loops stop colliding on the single local
stack: `devbox/Dockerfile` (snapshot: node 22, uv + Python 3.12, docker 27.0.3 + compose,
Chrome/chromium 1.62.1 + playwright-cli), `.crabbox.yaml` (Daytona provider, secrets forwarded via
`env.allow` under `doppler run`), `setup.sh` (idempotent boot of db+vectorizer → deps → migrate+seed
→ api/worker/web; verified locally to `STACK READY`), `cbx.sh` (up/e2e/tunnel/pw/get/down).
Blocked on a human `daytona login` before the `keptcash-test` snapshot can be built and a box leased.
Refs: PR #146, docs/TESTING.md "Cloud boxes", domains/foundation-chain/README.md.

## 2026-09-08 · Production images + Dokploy compose, same-origin /api routing · #ops #frontend
What: `backend/Dockerfile` (api / worker / migrate, one image), `frontend/Dockerfile` (Next standalone,
Clerk key as build arg), `deploy/docker-compose.yml` for Dokploy (db, vectorizer, one-shot migrate,
api, worker, web; every value from Doppler via Dokploy's integration). The browser now calls
`/api/*` on the app's own origin and Next proxies it to FastAPI (rewrites + middleware exclusion), so
one public host serves both, no CORS; server components go direct. New `images` CI job builds both
images (job saved as a patch: pushing workflow files needs the gh token's `workflow` scope). Proven: both images build, the compose stack comes up locally (migrate 0, api healthy, web
200, /api proxied, unauthenticated /api → 401 from FastAPI), local e2e 32/32 through the new routing.
Refs: PR #147, docs/DEPLOY.md, domains/foundation-chain/README.md.
## 2026-09-08 · crabbox + Daytona proven live: fresh box → STACK READY → e2e 29/29 · #ops #e2e
What: snapshot `keptcash-test` built and rebuilt (added `postgresql-client`: the e2e db helper
shells out to `psql`, which failed 10 specs on the first box); `cbx.sh` no longer lets the empty
`.env` template clobber Doppler-provided secrets under `doppler run` (the bug that skipped seeding
and started web without Clerk keys on the first box), and `up` reuses a live lease so it is
re-runnable. Daytona API key `crabbox-keptcash` (sandboxes + snapshots scopes) stored as
`DAYTONA_API_KEY` in Doppler `keptcash/dev` and machine-locally in `~/.config/crabbox/env`. Full
cycle on a fresh box: lease → setup.sh → `STACK READY` → Playwright 29 passed, 6 skipped, 0 failed
→ released. Also: `doppler login` on macOS stores the token in the keychain, which detached tmux
sessions cannot read; the plaintext token now sits in `~/.doppler/.doppler.yaml` (mode 600) so
`scripts/dev-local.sh` windows work again.
Refs: PR #148, domains/foundation-chain/README.md, docs/TESTING.md "Cloud boxes".

## 2026-09-08 · Embeddings move from OpenAI to Gemini: one Google key for the whole AI surface · #ai #ops
What: `0014_gemini_embeddings.sql` re-points the pgai vectorizer at `gemini-embedding-001` (litellm
implementation, 1536 output dims so `vector(1536)` stays), `app/ai/retrieve.py` embeds queries with the
same model through the Gemini API, and every compose/env/doc reference to `OPENAI_API_KEY` is gone. The
vectorizer worker and the LLM now share `GEMINI_API_KEY`. Not yet proven live: the pgai litellm path
needs a real key in Doppler (`test_vectorizer.py` loud-skips until then).
Refs: PR #153, domains/l4-payments-rag-evals/README.md.

## 2026-09-09 · e2e is the site's gate: every screen, every role, every service, the worker loop · #e2e #harness
What: the Playwright suite grew from 17 specs that skipped on empty data to a suite that seeds what only
QBO/Gmail/the LLM would create (`e2e/helpers/seed.ts`), signs in as each hardcoded account
(`helpers/session.ts` ACCOUNTS, real Clerk UI + TOTP) and drives every screen as a user: half flows,
stale screens, double submits, deep links to gone rows, RBAC + tenant isolation, the worker loop via
on-demand jobs (`engine-loop`), one case cradle to grave (`lifecycle`), live QuickBooks / Gmail / Nylas /
Gemini specs, a read-only smoke of the Dokploy site, `services.spec` (is everything up) and a 5xx /
page-error gate on every spec (`helpers/test.ts`). `planned.spec` holds fixme'd specs for unbuilt v1
surfaces. Harness: `scripts/lint-invariants.sh` (golden rules as greps) wired into checks.sh + CI;
`/verify` refreshed with the cbx.sh sandbox mode; `setup.sh` connects the sandboxes on a fresh box.
Findings for the code: sign-in loses the deep link (lands on `/`); the Doppler `E2E_QBO_REFRESH_TOKEN`
is stale (Intuit rotated it); the LLM path has no ADC on the Mac mini and Gemini billing is prepay-empty.
Refs: docs/TESTING.md, domains/foundation-chain/README.md.

## 2026-09-09 · e2e-ci-watch loop created + first run · #ops #e2e
What: new loop to triage the `e2e` CI job's raw logs (not just the red/green dot) into real
regressions vs. environment gaps vs. always-skipped tests. First run read the 7 `CI` runs from
#252 (2026-09-08T19:40Z) through #258 (merge of #161) — `e2e` was red the entire time. Found 5
tests failing identically on every run regardless of branch (deep-link
redirect after sign-in, a Clerk webhook returning 500 instead of 4xx, a missing `aria-current`,
a dashboard KPI mismatch, a client-side validation gap), a 2-phase QBO sandbox/secrets gap behind
3-4 more intermittent failures, and 5 tests (nylas-loop, email-loop, qbo-live, qbo-sync,
audit-agent) that never execute in any CI workflow at all.
Refs: domains/e2e-ci-watch/README.md (new), signals/e2e-suite-red-since-252.md (new).

## 2026-09-09 · recovered KPI stays visible after settlement · #product #e2e
What: Keep the dashboard metric grid rendered when recovered dollars exist even if all settled invoices fall outside the AR window, so a fresh payment match shows the DB-backed `$ recovered` total.
Refs: frontend/app/(app)/page.tsx (updated), issue #166.

## 2026-09-09 · Bucket A's 5 e2e regressions fixed in parallel via Codex/Orca orchestration · #e2e #ops
What: fixed all 5 sub-issues of #163 (auth deep-link losing the URL through Clerk MFA, an unsigned
Clerk webhook throwing 500 via an uncaught `EmptyWebhookSecretError`, the dashboard hiding its
whole KPI grid instead of just `$ recovered` going stale, the invoices bucket filter losing
`aria-current` because `+` URL-decodes to a space, and the Nylas local-part `pattern` regex needing
its hyphen escaped) as 4 parallel Codex workers in isolated worktrees, coordinating around
`dev-local.sh`'s single shared stack (fixed ports/tmux session — only one worktree's local stack
can run at a time). Each fix verified against its named `e2e` spec both locally and in real GitHub
CI. #164/#165/#166 merged to `main` (auto-closed); #167/#168 still open pending CI.
Refs: PR #180, #182, #183 (merged), PR #185, #186 (open), domains/e2e-ci-watch/README.md (updated).

## 2026-09-09 · ci-secrets loop created + first run · #ops
What: new loop owning the Doppler->GH Actions->runner credential path; first run confirmed issue #170's QBO secrets were absent (not rotated) until a bulk re-push at 02:55Z, and shipped a fail-fast preflight step in ci.yml's e2e job.
Refs: domains/ci-secrets/README.md (new), .github/workflows/ci.yml, issue #170.

## 2026-09-09 · #163 closed: all 5 bucket-A e2e regressions merged; #170 verified and merged too · #e2e #ops
What: merged PR #185 (#167) and #186 (#168), each confirmed green on its named `e2e` spec in real
CI first — completing bucket A (#164-168, PR #183/#182/#180/#185/#186). Closed parent #163 with its
sub-issue checklist updated to link every PR. Also reviewed and merged PR #181 (#170, a
different contributor's CI-secrets preflight fix) after resolving a real merge conflict against
this session's own doc edits, and independently verified it by diffing CI run #252 against #265:
the 5 QBO-caused failures it targeted are gone, no new ones introduced. Cancelled all 8
merge-triggered CI runs across the 5 PRs rather than let a known-long, known-red `e2e` job re-run
per merge. Deleted the 6 now-merged remote branches (cross-checked against GitHub's PR-merged
state, not git ancestry, since squash merges break `--merged` detection).
Refs: PR #185, #186, #181 (all merged), issue #163 (closed), domains/e2e-ci-watch/README.md
(updated).
## 2026-09-09 · embedding-pipeline loop created + first run · #ops #ai #e2e
What: new loop owning whether uploaded documents actually finish embedding. First run disproved
#172's prepay-billing premise — the live Gemini key embeds fine (`embedContent` HTTP 200) — and
found two independent causes instead. Cause 1: 0014 declared 1536 dimensions to the pgai column
but never to the API, so Gemini returned 3072 and the worker aborted on every document with
`expected 1536 dimensions, not 3072`; fixed by migration 0015
(`extra_options => {"dimensions": 1536}`), `test_vectorizer.py` green on a clean db. Cause 2:
that fix alone did not turn CI green — run 34339264263 still failed `rag.spec.ts:27` because
`ci.yml`'s `e2e` job only ever started the `db` service, never `vectorizer`, so no worker ran in
CI at all; fixed by starting `vectorizer` after `db` is healthy and adding `GEMINI_API_KEY` to
the required-secrets preflight. Both fixes are confirmed: CI run 34348243389 is fully green and
`rag.spec.ts:27` passes in 7.4s with zero `pending:` occurrences in the log.
Refs: domains/embedding-pipeline/README.md (new),
backend/migrations/0015_embedding_output_dimensions.sql (new),
domains/l4-payments-rag-evals/README.md, domains/e2e-ci-watch/README.md,
.github/workflows/ci.yml, issue #172.

## 2026-09-09 · sandbox-grants loop created + first run · #ops #e2e #integrations
What: new loop owning whether the e2e dev tenant's live OAuth grants are still honoured by the
provider — distinct from `ci-secrets` (does the value reach the runner) and `e2e-ci-watch` (what
did the logs say). First run probed both grants for real and disproved issue #171: the QBO grant
is live with ~100 days left and Intuit did not rotate it, and #171's failing run predates the
GH secret push that fixed it. Shipped `python -m app.connect_sandbox --check` as the loop's
instrument — exchanges each refresh token, prints days remaining, no DB, non-zero on a dead grant.
Refs: domains/sandbox-grants/README.md (new), backend/app/connect_sandbox.py,
backend/tests/test_check_grants.py (new), docs/TESTING.md, issue #171.

## 2026-09-09 · #173 closed: bucket-C Nylas + Gmail e2e specs wired, not re-consented · #e2e #ops
What: #174 (Nylas) and #175 (Gmail), dispatched as 2 parallel Sonnet-high-effort Orca workers, both
turned out to need wiring, not the fresh OAuth consent the tickets assumed — same shape as #171.
Merged PR #189 (#175: seeds the case `email-loop.spec.ts` needs, exports its id via `$GITHUB_ENV`)
and PR #188 (#174: `connect_nylas()` using the connector's existing no-OAuth hosted-mailbox path),
resolving their expected file-level conflict by hand after #175 landed first, plus a real bug found
live (`sync_health.email` missing, breaking `services.spec.ts:98`) and a real ordering fix (Nylas
now connects last, so its own quota exhaustion can't discard an already-working Gmail path). Both
specs ran for real in CI for the first time ever, surfacing 2 new findings filed separately rather
than folded in: #190 (Nylas sandbox org's grant quota exhausted) and #191 (a clear promise-to-pay
reply classified `HUMAN_REVIEW`). Closed #174 and parent #173.
Refs: PR #188, #189 (merged), issues #173/#174 (closed), #190/#191 (new),
domains/e2e-ci-watch/README.md (updated).

## 2026-09-09 · #169 closed: bucket-B QBO grant + embeddings PRs verified and merged · #e2e #ops
What: merged PR #184 (#171) and PR #187 (#172), both predating bucket C so both needed `main`
merged in and hand-resolved twice each. Verified each against its own real CI run before merging:
#171's `services.spec.ts:77`/`qbo-live`/`qbo-sync` green (34362661159, after rerunning a job an
unexplained mid-run cancellation had killed); #172's `rag.spec.ts:27` green in 3 separate runs
(12.8s/7.3s/12.9s). #172's last run also cascaded a fresh set of QBO-spec failures that looked
like a regression at first glance — traced to QBO's own sandbox rate limit (first seen hours
earlier, well before #172's changes existed on that branch), not this PR's diff; filed as #192
rather than misattributed or left blocking the merge. Closed #171 and parent #169 with comments:
neither #171's "stale token" nor #172's "billing" framing was the real cause, matching #174/#175's
own pattern earlier today.
Refs: PR #184, #187 (merged), issues #169/#171 (closed), #192 (new),
domains/e2e-ci-watch/README.md (updated).

## 2026-09-09 · fresh baseline finds #193, both it and #192 fixed and merged · #e2e #ops
What: pushed an empty commit to get the first non-mid-verification `e2e` baseline read all day —
89 passed, 1 hard fail, 2 flaky, 5 skipped; `acceptance.spec.ts` §17 passed for real in the
regular job for the first time. The 1 hard fail, `invoices.spec.ts:57`, turned out to be a
deterministic bug (same exact assertion in all 6 of today's runs, never the sibling one): its
`notDue` fixture always sorts last in `GET /invoices?limit=100`'s `due_date asc` order and drops
off the page once ~100+ other invoices exist — now routine since #171/#174/#175 made `qbo_sync`
run continuously against a growing real sandbox company. Filed #193, fixed by checking
`GET /invoices/{id}` instead (PR #194) — verified 0 hard failures on re-run. Separately dispatched
#192 to a Sonnet-high-effort Orca worker: found `qbo_sync`'s 429 handling was already correct and
only enriched its error message with Intuit's own fault detail, and argued (in the PR, reviewed
before merging) against demoting `qbo-live.spec.ts` to nightly — today's throttle was a
verification-burst artifact, not that spec's everyday footprint. PR #195 merged after a clean
conflict resolve and 2 reruns past an unrelated Google Chrome apt-repo outage. Nothing
bucket/issue-shaped remains open in `e2e-ci-watch`.
Refs: PR #194, #195 (merged), issues #193/#192 (closed), domains/e2e-ci-watch/README.md (updated).

## 2026-09-10 · #201 closed: QBO grant re-minted without a new OAuth round trip · #e2e #ops #infra
What: `e2e` went red on `services.spec.ts:77` again; unlike #171 this was a real `invalid_grant`,
confirmed by a direct Intuit token-endpoint call. Root cause: CI's static
`E2E_QBO_REFRESH_TOKEN` (Doppler) and the dev tenant's own DB-stored token (rotated by real live
usage) are two independent consumers of the same Intuit grant — either refreshing silently kills
the other's copy, and nothing ever wrote the live app's rotated token back to Doppler. Fixed by
pulling the currently-valid token straight out of the dev tenant's own `integrations` row
(decrypted with `APP_ENCRYPTION_KEY`) instead of a new consent screen — no human OAuth needed.
Verified `--check` live, Doppler→GH secret sync, and a fresh CI run (34440632389): 92 passed / 1
flaky (`email-loop.spec.ts`, pre-existing Gmail-timing flake, self-healed) / 4 skipped / 0 hard
failures, including `qbo-live.spec.ts`/`qbo-sync.spec.ts` running for real. Surfaced three
follow-ups left as backlog, not fixed: a duplicate `Dev Tenant` row in the local persisted DB, a
stale Gmail `ERROR` badge in the Integrations UI despite a live Gmail grant, and Intuit's app
config missing the localhost redirect URI (blocks a real new-consent round trip if ever needed).
Refs: issue #201 (closed), domains/sandbox-grants/README.md (updated), docs/TESTING.md (updated),
CI run https://github.com/ledgercross-team/ai-cash-recovery/actions/runs/34440632389.

## 2026-09-10 · CI wall-clock: 28 min to ~8 min, and §17 finally runs · #infra #ops
What: acceptance.spec.ts ran 17.5 min on every PR (74% of e2e test time) while the nightly built to run it skipped in 10s, never once executing it. Tagged it @nightly, gave acceptance.yml the connect_sandbox step it lacked, overlapped ci.yml e2e setup (159s->75s), and cut redundant waits in the suite. Also fixed two quiet bugs: email-loop.spec.ts had never passed, and every CI run burned a Nylas grant.
Refs: PRs #203 #204 #205 #206; [ci.yml](.github/workflows/ci.yml), [acceptance.yml](.github/workflows/acceptance.yml), [TESTING.md](docs/TESTING.md) (updated).

## 2026-09-13 · #202 closed: all 4 planned v1 surfaces shipped · #e2e #frontend #backend
What: the 4 remaining `planned.spec.ts` fixmes (dashboard live KPIs, flag-dispute UI, customer
detail, in-app notifications) scoped into #202 with 7 sub-issues, dispatched as parallel
Sonnet/Codex Orca workers in isolated worktrees (wave 1 backend+independent, wave 2 frontend
gated on its backend counterpart merging), each TDD'd against its named spec line and verified
against a real running stack with embedded evidence. Caught two real defects before accepting
completion: 3 of the wave-2 workers initially self-reported `succeeded` while their own summaries
admitted the real e2e run and PR never happened (new worktrees don't inherit Doppler's
path-scoped project link) — fixed via `doppler setup` per worktree and a same-terminal follow-up
dispatch; and one PR's embedded evidence images were never actually uploaded to the release
(confirmed via authenticated `gh`, fixed by uploading them for real).
Refs: PRs #216 #217 #215 #218 #219 #221 #220 (all merged); issues #207-213, #202 (closed);
domains/e2e-ci-watch/README.md (updated).

## 2026-09-13 · QBO grant re-minted again, then a real qbo_sync bug it had been hiding · #ops #backend
What: `E2E_QBO_REFRESH_TOKEN` went `invalid_grant` again (same desync pattern as #201), red on
`services.spec.ts:77` across every PR and every push to `main`. Re-minted via a real OAuth consent
round trip this time (local dev tenant had no connection to shortcut from) — registered the
missing Intuit redirect URI, connected QuickBooks locally, pulled the fresh `refresh_token` out of
the dev tenant's `integrations` row, pushed to Doppler (GH secret auto-synced). That unblocked
`qbo-live.spec.ts` to run live for the first time in a while, which then surfaced a real,
previously-invisible bug: QBO's eventual consistency let a sync's cursor advance past a
just-created invoice, permanently excluding it from every later delta query. Fixed with a 5-minute
lookback window on the delta query (upserts already idempotent, so re-covering it is safe).
Investigated and fixed via two `/orchestration` Codex workers (investigation, then a TDD
implementation); independently reran the new test file myself before opening the PR.
Refs: PR #222 (CI green, `qbo-live.spec.ts` 21.8s / `qbo-sync.spec.ts` 7.8s);
evidence/qbo-live-root-cause.md (new); domains/sandbox-grants/README.md,
domains/qbo-sync/README.md (both updated).

## 2026-10-04 · Spectrum UI redesign, keyboard layer, live fact guard on draft edits · #frontend #e2e
What: every screen restyled on one token system where each case state owns a hue; ⌘K palette, G/J/K keys, live sidebar counts, cases peek, toasts; approvals now ground human edits live with a TS port of engine/grounding.py (parity-checked on the backend's fixtures).
Refs: [l1-screens](domains/l1-screens/README.md) (updated), PR #227.
