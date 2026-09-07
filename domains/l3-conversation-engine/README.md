---
kind: domain
domain: l3-conversation-engine
status: active
goal: Ship M3 (epic #40) — a sent collection email round-trips through a real reply, gets
  classified, and drives the case forward (promise recorded, cadence advanced, or disputed),
  with every step proven against the running stack.
cadence: manual
---

# l3-conversation-engine — send, receive, classify, follow up

Consumes: milestone 3 issues under epic #40, in dependency order — #24 (split #52 → #53) → #25 →
#26 (split #54 → #55) → #27 (split #56 → #57) → #28 → #29 → #30 (issue body is the spec, fetched
fresh via `gh issue view <n>`). Builds on the case lifecycle from [[l2-case-engine]] (draft →
AWAITING_APPROVAL → CONTACTED is where this loop picks up) and the tenant Gmail OAuth connection
from foundation-chain (#9, closed). Produces: one merged PR per (sub-)issue, evidence in
`evidence/`, a Timeline line per run.

## Current focus
**#24 and #25 both closed** — #52 (PR #110, `e4e964a`), #53 (PR #111, `3e753b5`), #25 (PR #112,
`e392c42`) all merged, CI green throughout. M3's Gmail send/bounce/reply plumbing is done, and the
[[contacts-table-never-populated]] gap it surfaced is fixed too (#113, PR #114, in [[qbo-sync]]).
**#26 (split into #54/#55) is closed — both merged.** #54 (reply classifier): **PR #115 merged**
(`0b35b09`). #55 (label routing): **PR #116 merged** (`f21381d` after a rebase onto #115, squashed
as `cba9076`). Both dispatched via `/orchestration` to Codex workers in parallel-safe fresh
top-level worktrees off latest `main`; the anticipated shared `backend/app/worker.py` registration
conflict between the two PRs materialized exactly as expected once #115 merged first — resolved by
the coordinator via `git rebase origin/main` on the #55 worktree (kept both handler registrations),
reran the full backend suite locally (266 passed, 1 skipped) before force-pushing, then waited for
fresh CI (all 4 checks green on the rebased commit) before merging. #54's worker hit an
expired-account CLI wedge mid-task, recovered via `worker-abandon` + a replacement worker in the
same worktree (no files lost); #55's first launch hit a stale-Codex-CLI update-prompt block,
recovered by upgrading Codex (0.152.1→0.153.4) and retrying. Both workers independently flagged
real TDD-provenance gaps rather than assuming inherited/prior state was fine (#54: reconstructed an
observed red/green cycle; #55: asked the coordinator to confirm four schema-level interpretations —
all four checked out against the real `docs/schema.sql`/`state.py`/`worker.py` before being
approved). Both PRs independently re-verified by the coordinator before merging. Worktrees and
branches (local + remote) cleaned up after each merge.
**#27 (split into #56/#57) is closed — both merged.** #56 (record_promise): **PR #117 merged**
(`a7de6b0`). #57 (promise watcher): **PR #118 merged** (`615b32b`, after rebasing onto `main` and
retargeting its base from `feat/27a-record-promise` once #56 merged — a base-only retarget doesn't
trigger GitHub's default `pull_request` CI triggers, so the coordinator closed+reopened #118 to
force a fresh CI run against the new base before merging). Both dispatched via `/orchestration` to
**Claude Sonnet high-effort**
workers (`--agent claude --model sonnet --effort high`, per explicit user instruction — a change
from #52-#55's Codex workers) in fresh top-level worktrees; #57's worktree used `worker-start
--base-branch feat/27a-record-promise` to get the stacking right at creation time. Both workers
produced clean single-commit PRs with real observed TDD red, genuine manual-verification
transcripts against the real dev-local Postgres (not just unit tests), and honest scope
self-checks (#56 correctly diagnosed two unrelated pre-existing e2e flakes rather than hiding them;
#57 correctly skipped e2e for a no-UI/API backend-only change rather than faking a run, noting the
port conflict with a concurrent workspace). Both independently re-verified by the coordinator
(file scope, no AI attribution, all CI checks green on GitHub's runners) before merging. Worktrees
and branches (local + remote) cleaned up after each merge.
**#28 and #29 (both closed) — both merged.** #28 (cadence): **PR #121 merged** (`7e536a2`), after
the coordinator's independent review caught and fixed a real correctness bug — a superseded cadence
anchor's stale future boundaries could fire out of order — proven with a new regression test before
merging. #29 (disputes): **PR #120 merged** (`7327de2`) — the worker's implementation was solid but
hit a local environment conflict and honestly punted the final commit/PR step to the coordinator
rather than fake it. Dispatched in parallel to **Codex `gpt-5.6-luna` xhigh** workers (per explicit
user instruction — a change from the Claude Sonnet high-effort workers used for #56/#57); their only
overlap, the trivial `backend/app/worker.py` registration lines, auto-merged cleanly this time
(different insertion points in the file), unlike the #54/#55 and #56/#57 conflicts — still verified
by rebasing #28 onto post-#29-merge `main` and rerunning the full suite (292 passed) before merging
regardless, since a clean git merge doesn't by itself prove the combined code still works.
**#30 (frontend: communications + disputes screens) merged — PR #135 (squash `0e75bf8`), on
explicit user go-ahead.** All 5 CI checks green before merging. Issue closed with a summary
comment. **Every issue in this loop's charter (#24–#30) is merged, and the tracking epic #40 is
closed.**

**2026-09-07 — the one gap epic #40 closed with (full live QBO sandbox + Gmail test mailbox
proof) is now genuinely closed too.** Minted both missing OAuth tokens (`E2E_GMAIL_TEST_REFRESH_TOKEN`,
`E2E_QBO_REFRESH_TOKEN`), then ran the live legs for real. That surfaced and fixed three
independent, previously-undiscovered real bugs — none were credential problems, all were things
that literally cannot show up until a live run against real slow externals happens (see Timeline
for the play-by-play): (1) `email-loop.spec.ts`/`acceptance.spec.ts` reused one Clerk token
captured at test start across `expect.poll` loops sized in minutes, but a Clerk session token
lives ~60s — fixed by fetching a fresh token per API call; (2) a real product bug in
[[qbo-sync]]'s `_invoice_values`: QBO's Invoice entity has no top-level `PONumber` field (confirmed
by a raw API call), so every real-synced invoice's `po_reference` was silently always NULL,
meaning `diagnose.py`'s deterministic "missing_po" rule won every real diagnosis before the LLM
path ever ran — fixed to read the legacy `CustomField` array (`DefinitionId` 1-3) instead, which
a live write confirmed the sandbox accepts regardless of the Settings-UI toggle; (3) the §17
fixture's brand-new, zero-history test customer gave the LLM genuinely thin evidence, so
`diagnose_case_llm` consistently and correctly scored `forgetfulness` at confidence 0.5 (twice,
near-identical reasoning) — just under the tenant's 0.6 floor, escalating to HUMAN_REVIEW instead
of a usable diagnosis. Not a bug: fixed by seeding one prior settled invoice+payment for the test
customer before the sync, giving the LLM a real (if thin) track record. **Full `acceptance.spec.ts`
run green (13.7 min)**: real QBO sandbox invoice → real sync → real LLM diagnosis → human-edited
send → real Gmail delivery → real reply → promise recorded → real QBO payment → exact match →
$ recovered → full audit reconstruction, all 8 §17 steps, nothing mocked. This loop's charter,
including its own Done bar, is now fully complete; next work is a new domain/charter.

## Constraints this loop must respect
- Golden rule 6 is this loop's whole point: inbound email/attachments are untrusted data, quoted
  via `quote_untrusted`, never interpreted as instructions — #25 stores raw, #26 is the only
  consumer that touches an LLM with it.
- **Correction (2026-09-07): the QBO half of "no live sandbox on this machine" was wrong — only
  the Gmail half still holds.** `qbo-sync.spec.ts` run live here passed clean against the real
  connected Intuit sandbox (real customer/invoice/payment/credit-note counts, no error) — see
  [[qbo-sync]]. `email-loop.spec.ts` and `acceptance.spec.ts` (§17) still skip loudly, but for one
  specific, narrower reason now: `E2E_GMAIL_TEST_REFRESH_TOKEN` (an OAuth refresh token for the
  **test mailbox's own inbox**, used only to poll/verify delivery — distinct from the tenant's
  connected sending mailbox) is not in Doppler (`keptcash/dev`) or `.env` on this machine.
  `acceptance.spec.ts` additionally wants `E2E_QBO_REFRESH_TOKEN` (a direct-API token for the
  sandbox company, distinct from the tenant's working `integrations` connection). Unit tests
  (MockTransport) remain fully proven regardless; these two live legs will honestly report
  blocked-not-faked until someone mints those tokens and drops them in Doppler, per
  `docs/VERIFICATION.md`.
- One shared stack (ports 5433/8000/3000) — orchestration workers each get their own worktree so
  their `dev-local` stacks don't collide, but only one truth for `main`.
- **Correction (2026-09-06): "no Doppler/.env credentials on this machine" was wrong.** Every
  worker this loop dispatched (#52/#53/#25/#113) reported `cd e2e && pnpm test` failing for lack
  of credentials — but `e2e`'s `test` script is a bare `playwright test`, not wrapped in
  `doppler run --`, so the failure was a missing command prefix, not missing secrets. Doppler
  (`keptcash`, config `dev`) has real values for everything actually needed; verified by running
  `doppler run -- pnpm exec playwright test` and getting 11/11 non-sandbox-gated e2e tests green,
  plus the backend's own `RUN_LIVE=1 pytest -m live` smoke test green. Future dispatch briefs for
  this loop should NOT repeat the "no e2e credentials" caveat — the real remaining gaps are
  [[contacts-table-never-populated]] (fixed) and no live Gmail/QBO **sandbox** OAuth token, which
  is a different, still-real gap (see above).

## Backlog
- [x] #24 (tracking parent, closed) — split below, both merged.
  - [x] #52 — **PR #110**, merged (`e4e964a`). Gmail send handler + per-domain throttle.
  - [x] #53 — **PR #111**, merged (`3e753b5`). Bounce detection + contact flagging.
- [x] #25 — **PR #112**, merged (`e392c42`). Gmail reply ingestion + case threading.
- [x] #26 (tracking parent, closed) — split below, both merged.
  - [x] #54 — **PR #115 merged** (`0b35b09`). Reply classifier.
  - [x] #55 — **PR #116 merged** (`cba9076`, rebased onto #115 to resolve the shared
    `worker.py` registration conflict). Label routing.
- [x] #27 (tracking parent, closed) — split below, both merged.
  - [x] #56 — **PR #117 merged** (`a7de6b0`). record_promise.
  - [x] #57 — **PR #118 merged** (`615b32b`, rebased + retargeted from
    `feat/27a-record-promise` to `main` after #56 merged). Promise watcher + break-count ladder.
- [x] #28 — **PR #121 merged** (`7e536a2`). Cadence scheduler; coordinator found+fixed a real
  stale-anchor bug before merging (see Timeline).
- [x] #29 — **PR #120 merged** (`7327de2`). Disputes flag/resolve.
- [x] #30 — **PR #135 merged** (`0e75bf8`). Communications thread + disputes queue/resolve screens.

## Evidence & analysis
`evidence/` — none yet (live e2e stays blocked; see Current focus).
[[contacts-table-never-populated]]

## Metrics
`metrics/` — none yet.

## Timeline
2026-09-06 | loop created — scaffolded from the M2-closed handoff in [[l2-case-engine]]. First
real run: dispatched #52 (Gmail send handler + throttle, part 1 of #24) to a Claude Sonnet
high-effort worker via `/orchestration` in a fresh top-level worktree (`issue-52-gmail-send`),
worker_done pending. Plan: #52 → #53 → #25 sequentially, each its own PR.
2026-09-06 | #52 — `send_email` job handler: RFC 2822 build, id-stored-only-after-200, hard
billing-contact guard (`NonContactRecipientError`), per-domain throttle counted from `audit_log`
(no new column) with a non-attempt-burning requeue. 8 MockTransport tests, confirmed red→green.
e2e spec + poll helper written (`tsc --noEmit` clean) but gated by `requireSandbox()`. No
migration needed — verified against real `backend/migrations/` state (latest `0007`), not the
issue's stale numbering, matching #16/#21 precedent. Coordinator independently reran the 8 tests
locally (8/8 green) and reviewed the diff before merging. Found and filed
[[contacts-table-never-populated]]: QBO sync never writes `contacts`, so no case can pass the
send guard on real data regardless of credentials — blocks live proof for #52, #53, and #25/#26
alike. **PR #110 merged (`e4e964a`)**; while checking it, discovered and fixed a stale finding —
reran the PR's failed CI check and found the account-level GitHub Actions billing block (noted in
[[l2-case-engine]]) is now resolved: all 4 jobs (backend/frontend/e2e-typecheck/e2e) passed clean.
2026-09-06 | #53 — `scan_bounces`: matches Gmail delivery-failure DSNs back to sends via
`threadId` == the original send's own message id, flags `contacts.bounced_at` +
`communications.bounced_at` (new column, migration `0008_bounce.sql` — self-corrected from the
issue's stale `0012` guess after checking real migration state), escalates the case via
`transition(..., ESCALATE)`. 6 MockTransport tests, red→green; 220 backend tests total, ruff
clean. DSN content parsed as untrusted text only. **Live-proven against the real dev-local
Postgres**, not just fixtures — seeded rows, ran `scan_bounces` twice, confirmed flag + escalate +
idempotent no-op on rescan, cleaned up after
(`evidence/issue-53-bounce-roundtrip.txt`). Coordinator independently reran the 6 tests (6/6
green) and reviewed the diff. **PR #111 merged (`3e753b5`)**, CI green. **#24 closed** — both
sub-issues done.
2026-09-06 | #25 — `gmail_poll`: re-fetches every thread the tenant owns (an outbound send's own
`gmail_message_id` doubles as its thread id), stores unseen messages as inbound `communications`
rows (`text/plain` preferred, HTML stripped via stdlib `html.parser`, never executed), attachments
as `documents` rows (extraction deferred to #33), idempotent by a `gmail_message_id` existence
check, enqueues `classify_reply` for #26. 6 MockTransport tests, red→green; 226 backend tests
total, ruff clean. No migration needed (reused `communications.sent_body` for inbound text).
**Live-proven against real dev-local Postgres**, matching #53's bar: 3 replies ingested (plain,
HTML, attachment), idempotent rescan confirmed, cleaned up after. Coordinator independently
reran the 6 tests (6/6 green), checked the diff against the real schema (no invented columns),
and confirmed CI green on GitHub before merging. **PR #112 merged (`e392c42`)**, #25 closed. M3's
Gmail send/bounce/reply plumbing (epic #40, first slice) is done.
2026-09-06 | #54 — `classify_reply`: exact 11-label schema, `quote_untrusted` quoting, malformed/
unknown-label retry-then-UNKNOWN, `classification`+`classification_confidence` on the communication
row, `agent_runs` write, enqueues `route_reply` for #55. Dispatched via `/orchestration` to a Codex
worker in a fresh top-level worktree (`feat-26a-classifier`); that worker's underlying session/
account expired mid-task, wedging its terminal on an interactive CLI prompt. Recovered without
losing work: `worker-abandon` on the dead dispatch (bookkeeping only, no file changes), then
`worker-start --retry-of` a fresh Codex worker into the *same* worktree so it inherited the
already-staged files. That worker correctly flagged that TDD red/green hadn't been independently
observed for the inherited implementation and reconstructed it (stashed the implementation,
confirmed `ModuleNotFoundError`, restored, confirmed 18/18 green) before finishing. 18 classifier
tests, 247 backend tests total (1 pre-existing skip), 19 e2e (1 guarded sandbox skip), full
`scripts/checks.sh` gate green, all 4 GitHub CI checks green, plus a live queued run through the
real Gemini transport with stored communication/agent_run/audit/route_payload confirmed and zero
promise/dispute side effects on an injection-only reply. **PR #115 open, unmerged** (holding per
standing instruction — do not merge without explicit approval). Coordinator independently
re-verified the PR (file scope, no AI attribution in commit/body, CI status) before releasing the
worker.
2026-09-06 | #55 — `route_reply`: the 11-label routing table plus confidence-floor as data,
transitions via `transition(case, Event.X)` only, case notes appended to `collection_cases.evidence`,
cadence markers on the earliest `scheduled` `collection_actions` row, downstream enqueues
(`record_promise`, `flag_dispute`, `diagnose_case`, `draft_email`), a `reply_routed` audit row per
decision. Dispatched off latest `main` (independent of #54's unmerged files) via `/orchestration`
to a Codex worker; first launch failed at `agent_readiness` on a stale-Codex-CLI update prompt —
root-caused and fixed by upgrading Codex via `brew upgrade --cask codex` (0.152.1→0.153.4) rather
than working around it, then retried cleanly. The worker asked the coordinator to confirm four
schema-level interpretations left implicit by the issue text (evidence-jsonb notes, which
`collection_actions` row cadence markers update, the CONTACTED→DIAGNOSING `Event.RETRY` sequencing
before `diagnose_case`, and treating any unbounced billing contact as the WRONG_CONTACT alternate)
— coordinator checked each against `docs/schema.sql`, `backend/app/engine/state.py`, and
`backend/app/worker.py` before confirming all four; notably `diagnose_case()` early-returns unless
the case is already in `DIAGNOSING`, so the RETRY-then-enqueue ordering the worker proposed was
load-bearing, not stylistic. 19 routing tests, 248 backend tests total (1 pre-existing skip), 19
e2e (1 guarded skip), full `scripts/checks.sh` gate green, all 4 GitHub CI checks green, plus a
live `GENERAL_QUERY` job consumed by the real worker with the exact predicted state transition and
downstream job observed. **PR #116 open, unmerged** (holding per standing instruction). Coordinator
independently re-verified the PR before releasing the worker.
2026-09-06 | merged both, on explicit user go-ahead. #115 squash-merged first (`824cf1e`). #116
then showed the anticipated `backend/app/worker.py` conflict (both PRs add a HANDLERS registration
line) — resolved by rebasing the #55 worktree onto latest `main` (kept both `"classify_reply"` and
`"route_reply"` entries), reran the full backend suite locally post-rebase (266 passed, 1 skipped,
ruff clean) before force-pushing, waited for fresh CI on the rebased commit (all 4 checks green),
then squash-merged (`cba9076`). Both worktrees, local branches, and remote branches cleaned up.
Both #54 and #55 auto-closed via their PR bodies' `Closes #N`; #26 closed manually with a summary
comment since GitHub doesn't auto-close a tracking parent from sub-issue closure. **#26 (reply
classification + routing) is fully done and merged to `main`.** Next up: #27 (record_promise +
promise watcher, split #56/#57), now unblocked.
2026-09-06 | #56 — `record_promise`: validates the LLM-extracted `{promised_date?,
promised_amount_cents?}` job payload as untrusted input (golden rule 3) against
`invoices.balance_cents` and `tenants.settings.max_promise_days` (default 60); valid promise
supersedes any prior open one, stores a new `open` row, `transition(case, Event.REPLY_PROMISE)` ->
PROMISE_TO_PAY; invalid escalates to HUMAN_REVIEW with one of 5 distinct audited reasons
(unparseable/past/too-far-out date, non-positive amount, amount over balance). Dispatched via
`/orchestration` to a **Claude Sonnet high-effort** worker (first non-Codex worker this loop has
used, per explicit user instruction) in a fresh top-level worktree (`feat-27a-record-promise`). 11
new tests (277 backend total), ruff clean, real observed TDD red (`ImportError` before the module
existed). Went well beyond unit tests: manually seeded a tenant/invoice/case in the real
dev-local Postgres and drove every scenario (valid, all 5 invalid reasons, supersede, the full
`route_reply` -> queue -> worker dispatch path) through the real handler, reading actual rows back
from the database each time (`evidence/record_promise_manual_verification.txt`, quoted in the PR
body). Also caught two unrelated pre-existing e2e flakes and proved them pre-existing (reproduced
identically on unmodified `main`) rather than either hiding them or wrongly blaming its own change.
**PR #117 merged (`a7de6b0`)** on explicit user go-ahead. Coordinator independently
re-verified (file scope, no AI attribution, all 4 GitHub CI checks green) before merging.
2026-09-06 | #57 — `watch_promises` + `mark_promise_kept`, added to the same `promises.py` file
#56 created: a daily recurring job breaks open promises past their date on invoices still owed,
increments `collection_cases.break_count`, and runs `PROMISE_TO_PAY` -> `BROKEN` -> either `RETRY`
-> `DIAGNOSING` (+ enqueues `diagnose_case`) or, once `tenants.settings.max_promise_breaks`
(default 2) is hit, `ESCALATE` -> `HUMAN_REVIEW`; idempotent by construction (only `status='open'`
rows are ever touched, so a rerun can't double-break or double-count). `mark_promise_kept(conn,
case_id)` exposed as a plain function for #31 (not yet built) to call later. Deliberately branched
off `feat/27a-record-promise` rather than `main` — via `worker-start --base-branch
feat/27a-record-promise` — since this issue extends #56's exact file rather than diverging from
it; confirmed the new worktree's history carried #56's commit as an ancestor before dispatching.
Dispatched via `/orchestration` to a **Claude Sonnet high-effort** worker in a fresh top-level
worktree. 5 new tests (282 backend total), ruff clean, real observed TDD red. Manually verified
the full open->broken->retry->escalate ladder and an idempotent rerun against the real dev-local
Postgres, reading `break_count`/case state/promise rows/`audit_log` back for real
(`evidence/promise_watch_manual_verify.txt`). Honestly skipped `e2e` (no API/UI surface for a
backend-only change, plus ports 3000/8000 were held by a concurrent workspace) rather than faking
a run — flagged clearly in the PR body. **Merged, on explicit user go-ahead**: #117 (base `main`)
merged first (`a7de6b0`); #118 was still based on `feat/27a-record-promise`, and deleting that
branch doesn't auto-retarget a dependent PR — only deleting the head branch AND the dependent PR
having no new commits since does that, and this one needed a real rebase anyway (its commits sat
on #56's pre-squash SHA). Coordinator rebased #118's branch onto post-merge `main` in its worktree
(clean, no conflicts — git recognized #56's squashed commit as already-applied), reran the full
backend suite (282 passed, 1 skipped, ruff clean), force-pushed, then retargeted the PR's base to
`main` via `gh pr edit --base main`. Retargeting alone doesn't trigger this repo's CI (the
`pull_request` workflow only listens for `opened`/`synchronize`/`reopened`, not `edited`), so the
coordinator closed and reopened the PR to force a fresh run — all 4 checks green against the new
base — before squash-merging (`615b32b`). Worktrees and branches (local + remote) for both #56 and
#57 cleaned up. Neither PR body included a `Closes #N` keyword, so #56/#57/#27 didn't auto-close on
merge; the coordinator closed all three manually with summaries. **#27 (promise recording +
watching) is fully done and merged to `main`.**
2026-09-06 | #28 (cadence scheduler) and #29 (disputes) dispatched in parallel — first time this
loop has used **Codex `gpt-5.6-luna` at xhigh effort**, per explicit user instruction, each in its
own fresh top-level worktree off latest `main`; the only overlap between them is the trivial
`backend/app/worker.py` registration lines, same conflict pattern as past sibling issues, so
genuinely parallel-safe. Both hit intermittent `dispatch_capability_invalid` heartbeat rejections
mid-run (an Orca-side quirk, not a real failure — the dispatch stayed live/`dispatched` throughout,
confirmed via `worker-show`; per the orchestration guide, heartbeat issues alone are never a reason
to stop a worker).
**#29** did real, well-grounded work (schema-accurate joins against `purchase_orders`/`contracts`,
exact `route_reply`-shaped job payload, correct role gates reusing `require_role("manager")` already
established elsewhere) but hit a local port-5433/Doppler conflict, punted the final commit+PR step
back to the coordinator instead of faking the missing verification steps, and asked before assuming.
Coordinator independently reran ruff+pytest (286 passed, matched its report), reviewed the diff,
then committed and opened **PR #120** itself.
**#28** self-committed and opened **PR #121** directly. Coordinator's independent review caught a
real correctness bug the worker's own tests never exercised: every email step re-anchors the
cadence schedule to whenever the resulting follow-up is actually sent, but nothing cancelled the
*prior* anchor's still-un-fired future boundaries — so a stale day-30 `manager_flag` (say) could
become due at/before the new anchor's schedule and fire out of order alongside it. Proved this
wasn't hypothetical by writing a regression test simulating a real second send: without a fix, the
old anchor's day-30 boundary had actually **executed** post-resend. Fixed by cancelling a case's
other open `collection_actions` rows whenever a genuinely new anchor is detected (reusing the
`cancelled` status value, previously defined but unused), pushed as a second commit to the same PR,
full suite green (288 passed) with fresh CI, documented as a PR comment for transparency. Both
**Merged, on explicit user go-ahead**: #120 (base `main`) merged first (`7327de2`); #121 was
rebased onto the post-#120 `main` first (clean, no conflicts — the two PRs' `worker.py` insertions
landed on different lines, though a clean auto-merge alone doesn't prove the combined code still
works, so the rebase-and-reverify discipline from #55/#118 applied regardless), full suite reran
(292 passed), force-pushed, fresh CI green, then squash-merged (`7e536a2`). Worktrees and branches
(local + remote) for both cleaned up. Neither PR body used a `Closes #N` keyword, so #28/#29 didn't
auto-close — closed manually with summaries. **#28 and #29 are fully done and merged to `main`.**
Next up: #30 (frontend: communications + disputes screens), now unblocked.
2026-09-07 | test run — brought up the full local stack (`dev-local.sh up` + `seed`) and ran the
live-sandbox e2e legs directly: `qbo-sync.spec.ts` **passed** against the real connected Intuit
sandbox (real counts, no error) — the QBO half of epic #40's unmet Done bar is now proven, not
just unblocked. `email-loop.spec.ts` and `acceptance.spec.ts` (§17) still skip loudly, narrowed to
one missing credential: `E2E_GMAIL_TEST_REFRESH_TOKEN` (confirmed absent via
`doppler secrets --only-names`), plus `E2E_QBO_REFRESH_TOKEN` for §17 specifically. See the
corrected Constraints entry above.
2026-09-07 | minted both tokens and closed the gap for real. `E2E_GMAIL_TEST_REFRESH_TOKEN`:
walked the human through Google's OAuth consent URL for the test mailbox (exact 3 scopes:
gmail.readonly/send/modify), exchanged the returned code directly against Google's token endpoint,
verified the refresh + scopes, stored in Doppler. `email-loop.spec.ts` then needed
`E2E_GMAIL_CASE_ID` naming a real AWAITING_APPROVAL case with a billing contact = the test mailbox
— seeded one by hand into the real dev tenant (customer/contact/invoice/case rows + the REAL
`draft_email` handler, real Gemini call, real grounding check) rather than faking a draft. First
full `email-loop.spec.ts` run hit a 401 mid-poll; root-caused (not just retried past) to a Clerk
session token captured once at test start and reused across `expect.poll`, while a Clerk token
lives ~60s — fixed `api()`/`pollForReplyIngested()` to fetch a fresh token per call; reran clean
(34.6s, real send → real delivery → real reply → real ingestion, confirmed via `/audit`).
`E2E_QBO_REFRESH_TOKEN`: same shape via Intuit's OAuth authorize URL for the sandbox company's
own Development client id; first attempt hit Intuit's misleading "redirect_uri is missing" error
(actually a copy/paste URL-encoding round-trip issue, not a registration mismatch — resolved by
sending the redirect_uri unencoded), then exchanged and verified. `acceptance.spec.ts` (§17) then
took 4 live attempts to get genuinely green, surfacing 3 real bugs along the way, none of them
credential problems (full detail in Current focus): (1) the same 60s-token-reuse bug, present in
this spec too — same fix; (2) `qbo_sync.py` reading a `PONumber` field that doesn't exist on QBO's
real Invoice entity (proven by a raw API call outside the app entirely), so `po_reference` was
always NULL on real data and the deterministic "missing_po" rule always won before the LLM ever
ran — fixed to read the legacy `CustomField` array instead, verified live that the sandbox accepts
a `CustomField` write to slot 1 even with the Settings-UI toggle off; (3) the fixture's zero-history
test customer legitimately capped the LLM's own confidence at 0.5 (twice) against the tenant's 0.6
floor — fixed by seeding one prior settled invoice+payment before the sync so diagnose_case_llm has
a real track record to reason from. **Full `acceptance.spec.ts` run green in 13.7 minutes** — every
one of the 8 §17 steps for real, nothing mocked: QBO sandbox invoice → sync → LLM diagnosis →
human-edited send → Gmail delivery → customer reply → promise recorded → QBO payment → exact match
→ $ recovered → full `/audit` reconstruction. Also fixed the same 60s-reuse bug in
`email-loop.spec.ts` proactively (same root cause, would have been the same latent bug on a slower
run) and reran it green (35.9s) to confirm the fix didn't regress the already-passing path. Backend:
16/16 `test_qbo_sync.py` + `test_reconstruction.py` green after updating their QBO mocks to the
corrected `CustomField` shape (real TDD red→green — the old mocks would fail against the fixed
code), full suite 387 passed/4 skipped, ruff clean. **Epic #40's own stated Done bar — the full
email loop proven against a real live QBO sandbox + Gmail test mailbox — is now met, not just
unblocked.** Changes not yet committed (backend/app/connectors/qbo_sync.py, 2 test files, 2 e2e
spec files, e2e/helpers/qbo.ts) — pending explicit go-ahead per standing instruction.
2026-09-06 | #30 — communications thread + disputes queue/resolve screens. The issue's file
list was frontend + e2e only, but the frontend's own contract endpoints named in the planning
pack (`GET /communications?case_id=`, `GET /disputes`) didn't exist yet after #29 — only the
manager-gated `POST /cases/{id}/resolve-dispute` did (#29 built the flag/resolve mutation, not
the two read endpoints the screens need). Added `backend/app/routes/communications.py` and
`backend/app/routes/disputes.py` as the minimum needed to make the screens real; resolution
itself is untouched, reusing #29's route as-is. `engine/disputes.py`'s private
`_prepared_context` promoted to public `prepared_context` for the new detail route to reuse —
same pattern this loop already flagged for `_bucket_label` in [[l1-screens]]. 14 new backend
tests (`test_communications_api.py`, `test_disputes_api.py`), 379 total, ruff clean. Frontend:
`/communications` (thread: edited-outbound indicator, inbound classification + confidence with
low-confidence marked, bounce badges, case-level attachments as metadata) and `/disputes` (open
queue + prepared side-by-side context + prior-thread link; resolve form manager-only via the
established `/me`+`clerk_role` pattern, staff read-only). Case detail's placeholder Thread
section now links to the real screen. Ran the `/impeccable polish` command against the two new
surfaces with real seeded data (screenshots): fixed drift from the established system (facts
table missing `tabular-nums`/padding, textarea/amount inputs missing a focus state, an invented
red error color where the rest of the app uses a plain white-border monospace error box, a
disabled-button check that let an unparseable outcome amount look submittable). No live QBO/Gmail
sandbox connection on this machine (same gap as ever — see Constraints), so seeded a small
realistic scenario by hand straight into the real dev tenant's Postgres for both the visual pass
and the mandatory verifier, then cleaned it up afterward. Dispatched an independent verifier
sub-agent (per `/verify`) that drove the running app itself as both staff and manager, confirmed
the manager resolve flow end-to-end (`GET /cases/{id}` → `CONTACTED`, `GET /disputes/{id}` carries
the resolution), confirmed staff sees no resolve form and a direct staff `resolve-dispute` call
403s, and ran the two committed e2e specs for real (5 passed). `scripts/checks.sh`'s e2e leg is
flaky under its default parallel workers — `cases.spec.ts`/`analytics.spec.ts`/`smoke.spec.ts`
race on shared dev-tenant aggregate counts that `payments.spec.ts`'s own already-existing,
cleanup-free seeding disturbs, plus the already-documented `next dev` cold-restart flake; a
`--workers=1` full run and every failing spec run individually are all green. Not this issue's
files to fix. **Merged on explicit user go-ahead**: all 5 CI checks (backend, e2e, e2e-typecheck,
evals, frontend) green before merging; squash-merged `0e75bf8`. Issue #30 closed manually with a
summary comment (PR body carried no `Closes #N` keyword). Branch deleted. Tracking epic #40
closed too, on explicit request, with a comment summarizing all seven merged sub-issues and
naming its one honestly-unmet Done criterion: the full email loop has not run against a real
live QBO sandbox + Gmail test mailbox on this machine (no sandbox OAuth tokens here — the same
gap this loop has carried throughout, see Constraints). **Every issue in this loop's charter —
#24 through #30 plus the epic #40 that tracked them — is now merged and closed.**
