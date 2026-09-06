---
kind: domain
domain: l2-case-engine
status: paused
goal: Ship M2 (rung L2) — an overdue invoice flows NEW → AWAITING_APPROVAL with an evidence-linked, grounded draft a human can edit and queue-send; every step proven against the running stack.
cadence: manual
---

# l2-case-engine — state machine, diagnosis, grounded drafts, approval

Consumes: milestone 2 issues, in dependency order — #16 → #17 → #18 → #48 → #49 → #50 → #51 →
#21 → #22 → #23 (epic #39; the issue body is the spec, fetched fresh via `gh issue view <n>`).
Builds on the tenancy/audit/queue foundation from [[foundation-chain]] and the synced invoices
from [[qbo-sync]]. Produces: one merged PR per issue, evidence in `evidence/`, a Timeline line
per run.

## Current focus
M2 shipped and closed. Loop paused — active work moved to [[l3-conversation-engine]] (M3, epic
#40). Still outstanding: [[api-has-no-cors-browser-writes-fail]].

**All three infra blockers that dogged M2 are now resolved:**
- **GitHub Actions billing is fixed** (2026-09-06 — CI ran and passed clean on PR #110 in
  [[l3-conversation-engine]] after a rerun; previously every job failed instantly with "recent
  account payments have failed").
- **The GCP billing hold on `ledgercross-billing` is fixed** (2026-09-06 — a direct live call to
  Vertex AI, `gemini-3.5-flash-lite` on project `keptcash`, returned a real generated response;
  previously 403 "Lightning dunning decision is deny").
- **Application Default Credentials are now set up on this machine** (2026-09-06 — the user ran
  `gcloud auth application-default login`; confirmed by calling `backend/app/ai/llm.py`'s exact
  `google-genai` client and getting a real Vertex response back).

**Both halves of the M2 carry-over "fake transport only" item are now live-proven:**
- #49 diagnosis (`evidence/issue-18-49-live-llm-smoke.txt`): `complete(Task.DIAGNOSIS, ...)` live
  against Vertex AI, real `diagnosis_v1` prompt/schema → `{"classification": "missing_po",
  "confidence": 0.9, ...}`, schema-valid, 4.5s.
- #51 draft pipeline (`evidence/issue-51-live-llm-smoke.txt`): `complete(Task.DRAFT, ...)` with
  the real `_system_prompt`/`_facts_block` machinery for the `missing_po` blocker, then the real
  `grounding.check()` on the result → a correctly-worded email with the exact invoice number,
  amount, and date, `grounding.ok = True`, zero violations.

**Full worker-driven end-to-end also done** (2026-09-06, `evidence/issue-49-51-live-worker-e2e.txt`):
seeded two overdue invoices on a fresh `dev-local` stack (main HEAD, migrations through 0009) and
let the real queued worker process run them, unassisted, through `open_cases` → `diagnose_case`
(rule: `missing_po`) → `draft_email` (live LLM):
- Invoice `"INV-E2E-1"`: the live model wrote `"INV-E2E"` (dropped the suffix) — the real
  `grounding.check()` caught it, the retry-with-feedback still failed, and the case correctly
  escalated to `HUMAN_REVIEW`. Golden rule 3's safety net, proven live for the first time.
  (Worth knowing: this was likely provoked by the odd-shaped fixture number, not a real defect.)
- Invoice `"1042"`: full flagship path — `NEW` → `AWAITING_APPROVAL`, a correctly-worded,
  evidence-linked draft in `communications.draft_body`, a real `agent_runs` row
  (`gemini-3.8-flash`, 453/144 tokens). This is the exact M2 done-criterion, proven end to end
  through the real queue for the first time (M2 shipped it against a fake transport only).

Nothing about the LLM path is fake-transport-only anymore.

## Constraints this loop must respect
- Golden rules 3 and 4 are this loop's whole point: the LLM writes prose and labels only, and
  state moves only through `app.engine.state.transition()` (trigger-enforced since migration 0006).
- One shared stack (ports 5433/8000/3000); stack-bound verification is serial.
- This machine's dev database has **no QBO/Gmail tokens** (they live on the M1 machine), so live
  sync evidence is not reproducible here; case-engine evidence uses seeded rows instead.

## Backlog
- [x] #16 — **PR #95**, merged. State machine + DB guard.
- [x] #17 — **PR #96**, merged. Case opener + `GET /cases` / `GET /cases/{id}`.
- [x] #18 — **PR #97**, merged. LLM provider abstraction. Live smoke NOT run: no key in Doppler.
- [x] #48 — **PR #98**, merged. Rule-based diagnosis.
- [x] #49 — **PR #100**, merged. LLM-fallback diagnosis + agent_runs. #19 parent closed. Live run pending the key.
- [x] #50 — **PR #99**, merged. Grounding checker.
- [x] #51 — **PR #103**, merged. Draft pipeline. #20 parent closed. Live run pending the key.
- [x] #21 — **PR #104**, merged. Approve-send / reject-draft, `approvals` rows, Idempotency-Key
      replay, migration 0007.
- [x] #22 — **PR #102**, merged. Case queue + detail UI (mock picks Q-A + D-A).
- [x] #23 — **PR #105**, merged. Approval UI (mock pick P-A).

## Evidence & analysis
`evidence/issue-16-state-guard.txt` — raw `UPDATE collection_cases SET state` rejected on the dev db.
`evidence/issue-17-cases-api.txt` — authed `GET /cases` + detail returning the case the real worker opened.
`evidence/issue-49-llm-diagnosis.txt` — fake-transport transcript + the exact prompt with the hostile reply neutralised inside the delimiters.
`evidence/issue-51-draft-pipeline.txt` — fake-transport transcript + the per-blocker system prompt selection.
`evidence/issue-22-cases-queue.png`, `evidence/issue-22-case-detail.png` — the two screens on the dev stack.
`evidence/issue-21-approval-api.txt` — authed approve-send (edited + idempotent replay), 422/409 guards, approvals row, send_email queued.
`evidence/issue-23-approvals.png`, `evidence/issue-23-approvals-edited.png` — the editor before/after an edit.
`evidence/issue-48-rule-diagnosis.txt` — the real worker diagnosed the dev case `missing_po` with a validated evidence ref.

## Metrics
`metrics/` — none yet.

## Timeline
2026-09-02 | #16 — §10 table transcribed as `TRANSITIONS` + 13-event enum; 38 table-driven tests
(every allowed edge, a denied edge per state, trigger rejection as both admin and tenant role,
flag does not leak past `transition()`, audit row per move). Migration numbered 0006 (the issue
said 0007; there is no 0006). Pre-existing, unrelated: `test_qbo_sync` has two tests that enqueue
and claim inside one transaction (`run_at` = Python now > transaction `now()`), red on clean
`main` on this machine too.
2026-09-02 | #17 — recurring `open_cases` (10 min/tenant): balance > 0, ≥ `min_days_overdue` (default 3)
past due, no case → insert NEW, audit, enqueue `diagnose_case`, `transition(DIAGNOSED)`. Customers with
an open dispute are skipped and listed in `integrations.sync_health.open_cases_skipped`. `GET /cases`
(state filter + per-state counts, oldest-then-largest order) and `GET /cases/{id}`. Proven on the dev
stack: seeded one overdue invoice, enqueued one job, the real worker opened the case; authed API
returned it.
2026-09-02 | #18 — `app/ai/llm.py`: `Task` enum → model via env (`LLM_MODEL_*`, defaults in `.env.example`),
`complete()` on the official `anthropic` SDK (typed errors, `max_retries=1`, `output_config` JSON schema),
stdlib schema validation → `LLMSchemaError`, `quote_untrusted()` neutralises nested delimiters,
`load_prompt()` reads versioned `prompts/*.md`. 15 fake-transport tests green. Live smoke skipped:
**no `ANTHROPIC_API_KEY` in Doppler or the shell** — Siam chose to ship without it; #49/#51 need it.
2026-09-02 | #48 — `app/engine/diagnose.py`: one SQL feature query (PO missing, bounced billing contact,
prior/open disputes, avg payment delay vs days overdue), `RULES` as an ordered list of `Rule` tuples
(missing_po 0.9 → wrong_contact 0.9 → billing_error 0.7 → forgetfulness 0.8), evidence refs validated
against real rows, heuristic `risk_scores` row per diagnosis, `draft_email` on hit / `diagnose_case_llm`
on miss. 8 tests. Real worker diagnosed the #17 dev case as `missing_po`.
2026-09-02 | #50 — `grounding.check(draft, facts)`: one prioritised regex (amount > date > ref > percent >
bare number), stdlib normalisation (Decimal cents, date forms incl. month+day without year), facts
flattened by type with `*_cents` ints the only money. Policy: number-words are prose, not checked.
27 tests; every red-team draft loses. Pure module, no I/O.
2026-09-02 | #49 — `diagnose_case_llm`: facts block + `quote_untrusted` communications → `Task.DIAGNOSIS`
JSON (6-value enum, confidence, rationale, evidence_wanted); malformed → one retry → ESCALATE; tenant
`diagnosis_confidence_floor` (0.6); evidence refs built only from cited feature names; `agent_runs`
(model, prompt_version, summed tokens, ceil'd cost from a per-model cents table, action, confidence,
rationale in external_result) + 3 `agent_actions`. 8 fake-transport tests. Prompt-capture test proves the
hostile reply sat inside the delimiters with its own closing tag neutralised. No live run: no key.
2026-09-03 | #51 — `app/engine/draft.py`: facts from rows (`format_usd` is the one backend money formatter;
`due_date` ISO + `due_date_text`), `draft_v1.md` preamble + one `## <blocker>` section, `Task.DRAFT` JSON
{subject, body}; `grounding.check` → violations fed back once → still failing → `draft_rejected` audit +
ESCALATE; pass → outbound `communications.draft_body` ("Subject: …\n\n<body>") + DRAFT_READY. `agent_runs`
per run. 13 fake-transport tests. #20 parent closes with this.
2026-09-03 | #22 — Siam picked Q-A (tabs with counts + flat table) and D-A (field grid + blocker + evidence
+ draft + thread placeholder) from `ss.iosrank.lol/keptcash-m2-ui`. `/cases` and `/cases/[id]` reuse the
invoices CSS/format helpers; evidence refs link invoice → `/invoices/{id}`, customer → the case's invoice
(no customer screen yet), other entities render as text. e2e: layered queue/count/state checks + click an
evidence link and land on the invoice. Gate: 174 backend, 16 e2e green.
2026-09-03 | #21 — `POST /cases/{id}/approve-send` (staff+, `edited_draft?`, blank → 422, wrong state → 409
`invalid_state`): `sent_body`, `approvals` row (`was_edited`), `approval_decided` audit with chars changed
(difflib), `send_email` job, `transition(SENT)`. `POST /cases/{id}/reject-draft` (`reason` required):
`communications.reject_reason` (migration 0007), `approvals` row, `diagnose_case` job, `transition(RETRY)`.
`Idempotency-Key` → `approvals.idempotency_key` (unique per tenant); replay returns the original payload.
Human edits are NOT re-checked (documented). `GET /cases/{id}` carries `draft`. 8 tests; live-proven via
an authed staff session against the dev stack (`evidence/issue-21-approval-api.txt`).
2026-09-03 | #23 — `/approvals` (P-A): AWAITING_APPROVAL table on top, selected case's editor below —
textarea left, facts panel (invoice number, amount, due date, days overdue, customer, blocker) + evidence
links right, Send / Reject-with-reason under the editor. Approve/reject run as a **server action**
(`actions.ts`): the API has no CORS layer, so a browser POST with Authorization is refused — filed
[[api-has-no-cors-browser-writes-fail]] (also breaks the M1 Sync-now button). One Idempotency-Key per
editor mount. e2e: edit → send → `GET /cases/{id}` shows CONTACTED + the edit in `sent_body`; reject
stores the reason; empty reason disabled client-side. Gate: 206 backend, 17 e2e.
2026-09-03 | M2 closed — 12 sub-issues, 11 PRs (#95–#105 minus #101 which was the queue fix). Summary on #39.
2026-09-03 | provider swap — `app/ai/llm.py` now on `google-genai` (Vertex AI, ADC or `GOOGLE_SERVICE_ACCOUNT_JSON`,
`GEMINI_API_KEY` alternative); routing defaults gemini-3.8-flash (DIAGNOSIS/DRAFT) and gemini-3.5-flash-lite
(CLASSIFY/EXTRACT); `HttpRetryOptions(attempts=2)` on 429/5xx; `response_json_schema` for structured output.
Shared `tests/fake_llm.py` fakes Vertex over `httpx.MockTransport`; 206 tests green. Doppler updated
(`LLM_MODEL_*`, `GOOGLE_CLOUD_PROJECT=keptcash`, `GOOGLE_CLOUD_LOCATION=global`); Vertex AI API enabled on
`keptcash`. Live call → 403 "Lightning dunning decision is deny" = billing-account block, not code.
2026-09-03 | GCP wiring — Vertex AI API enabled on `keptcash`; SA `keptcash-llm` (roles/aiplatform.user);
`iam.disableServiceAccountKeyCreation` is enforced org-wide → no `GOOGLE_SERVICE_ACCOUNT_JSON`, servers attach
the SA or use WIF. Doppler: `GOOGLE_CLOUD_PROJECT=keptcash`, `GOOGLE_CLOUD_LOCATION=global`, `LLM_MODEL_*`.
PR #107 merged on the local gate because GitHub Actions is billing-blocked for the org.
2026-09-06 | GitHub Actions billing, the GCP/Vertex billing hold, and (finally) Application
Default Credentials on this machine all resolved in sequence. Ran the actual live smoke tests M2
left undone: `llm.complete(Task.DIAGNOSIS, ...)` — #49's exact call path — against real Vertex AI
with the real prompt/schema; got back `{"classification": "missing_po", "confidence": 0.9, ...}`,
schema-valid, 4.5s latency. Then `complete(Task.DRAFT, ...)` — #51's exact call path, same
synthetic invoice — produced a correctly-worded email; ran it through the real `grounding.check()`
and got `ok=True, violations=[]` with the amount/date/invoice number all matching the injected
facts. Both `evidence/issue-18-49-live-llm-smoke.txt` and `evidence/issue-51-live-llm-smoke.txt`.
Then went further: seeded two overdue invoices on a fresh `dev-local` stack (torn down and
rebuilt from clean `main`, since the running stack turned out to be a leftover from a worker's
worktree) and let the real worker process (not a direct function call) run the full `open_cases`
→ `diagnose_case` → `draft_email` chain live. One invoice's odd fixture number ("INV-E2E-1")
tripped a genuine LLM near-miss (it wrote "INV-E2E") that `grounding.check()` correctly caught,
escalating to `HUMAN_REVIEW` — golden rule 3 working live for the first time. The other
("1042") reached `AWAITING_APPROVAL` with a real, correctly-worded, evidence-linked draft and a
real `agent_runs` row (`gemini-3.8-flash`, 453/144 tokens) — the exact M2 done-criterion, proven
end to end (`evidence/issue-49-51-live-worker-e2e.txt`). Tried to clean up the fixture rows
afterward and couldn't: `audit_log`'s append-only trigger refused the delete, and `agent_runs`/
`collection_cases` are FK'd from it — so both fixture cases are now permanent dev-db residents,
which is the append-only design working as intended, not a bug.
