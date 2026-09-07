import { expect, test, type Page } from "@playwright/test";
import { API_URL, requireSandbox } from "../helpers/env";
import {
  fetchOriginalHeaders,
  pollForGmailMessage,
  requireGmailTestMailboxCredentials,
  sendGmailReply,
  testMailboxAccessToken,
} from "../helpers/gmail";
import {
  cleanupQboArtifacts,
  createOverdueQboInvoice,
  createQboCustomer,
  createQboPayment,
  qboSession,
  requireQboSandboxCredentials,
  type QboArtifacts,
  type QboSession,
} from "../helpers/qbo";
import { authedContext, clerkToken } from "../helpers/session";

/**
 * Planning pack §17, verbatim, against the REAL QuickBooks sandbox and the
 * REAL Gmail test mailbox (#37). Nothing is stubbed and nothing it asserts on
 * pre-exists: the invoice, the customer, the payment and every row the
 * product derives from them are created by this run under one
 * `e2e-<timestamp>` tag, and the QBO artifacts are cleaned up afterwards.
 *
 * Every step is layered: what the screen shows is checked against what the
 * API returns, and step 8 rebuilds the whole lifecycle from `GET /audit`.
 *
 * The product's jobs are recurring (`backend/app/worker.py`): qbo_sync 5 min
 * (also on demand via POST /integrations/qbo/sync), open_cases 10 min,
 * gmail_poll 2 min, match_payments 5 min. The spec never shortcuts them — it
 * waits, with timeouts sized to those schedules, so a green run is proof the
 * deployed loop works unaided. Budget ~45 minutes end to end.
 *
 * Prerequisites (each one missing is named in the skip message, never a
 * silent pass): the sandbox env guard, the test mailbox's own OAuth grant, an
 * OAuth grant for the sandbox company, and — human-only, via the app's own
 * OAuth flows — the dev tenant's QBO and Gmail connections in `integrations`.
 */

const RUN_BUDGET_MS = 45 * 60_000;
const SYNC_TO_CASE_MS = 20 * 60_000; // sync ≤5 min after trigger + open_cases every 10 min
const DIAGNOSE_MS = 5 * 60_000; // diagnose (LLM) → draft (LLM), enqueued back to back
const MAIL_ARRIVAL_MS = 5 * 60_000;
const REPLY_INGEST_MS = 8 * 60_000; // gmail_poll every 2 min; classify → route → promise follow
const PAYMENT_TO_CLOSE_MS = 15 * 60_000; // sync on demand + match_payments every 5 min

type EvidenceRef = { entity: string; id: string; field: string; note: string };
type CaseItem = {
  id: string;
  state: string;
  blocker_type: string | null;
  blocker_confidence: number | null;
  evidence: EvidenceRef[];
  invoice: { id: string; number: string; amount_cents: number; balance_cents: number };
  customer: { id: string; name: string };
};
type CaseDetail = CaseItem & {
  draft: { communication_id: string; draft_body: string; sent_body: string | null } | null;
};
type AuditItem = {
  id: string;
  actor_type: string;
  action: string;
  entity_type: string;
  entity_id: string;
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
  at: string;
};
type Integration = { provider: string; status: string };
type MatchedPayment = {
  id: string;
  amount_cents: number;
  matched_by: string;
  invoice: { id: string; number: string };
};
type Communication = { id: string; direction: string; classification: string | null };

// Independent of frontend/lib/money.ts on purpose (layered check).
function usd(cents: number): string {
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(cents / 100);
}

function isoDate(daysFromToday: number): string {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() + daysFromToday);
  return d.toISOString().slice(0, 10);
}

/**
 * Fetches a FRESH Clerk token per call rather than accepting one captured
 * earlier: a Clerk session token lives ~60s, but this spec's `expect.poll`
 * loops run for minutes (up to `SYNC_TO_CASE_MS` = 20min) waiting on real
 * QBO sync / LLM diagnosis / LLM draft generation, so a token captured once
 * at the top of the test reliably expires mid-poll on any real (non-instant)
 * run — this bit only surfaces once the suite runs against genuinely live,
 * slow externals rather than a fast mocked backend.
 */
async function api<T>(page: Page, path: string): Promise<T> {
  const token = await clerkToken(page);
  const res = await page.request.get(`${API_URL}${path}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(res.ok(), `${path}: ${await res.text()}`).toBe(true);
  return (await res.json()) as T;
}

/** Oldest-first audit trail of one entity (the API pages newest-first). */
async function auditFor(page: Page, entityType: string, entityId: string) {
  const { items } = await api<{ items: AuditItem[] }>(
    page,
    `/audit?entity_type=${entityType}&entity_id=${entityId}&limit=100`,
  );
  return items.reverse();
}

/** A skip nobody can miss: the list reporter prints skips without their
 * reason, so the reason goes to stderr as well as the test annotation. */
function skipLoudly(reason: string): never {
  const message = `SKIPPED — ${reason}`;
  console.error(`\n[acceptance] ${message}\n`);
  test.skip(true, message);
  throw new Error(message); // unreachable: test.skip throws; keeps the `never` honest
}

const stamp = `e2e-${Date.now()}`;
const state: { session?: QboSession; made: QboArtifacts } = { made: {} };

test.describe.configure({ mode: "serial" });
test.use({ video: "on", trace: "on" });

test.describe("planning pack §17 acceptance scenario", () => {
  test.beforeAll(() => {
    const missing: string[] = [];
    for (const check of [requireSandbox, requireGmailTestMailboxCredentials, requireQboSandboxCredentials]) {
      try {
        check();
      } catch (error) {
        missing.push((error as Error).message);
      }
    }
    if (missing.length > 0) skipLoudly(`§17 prerequisites missing:\n  - ${missing.join("\n  - ")}`);
  });

  test.afterAll(async () => {
    if (state.session) await cleanupQboArtifacts(state.session, state.made);
  });

  test("overdue invoice → diagnosis → human-edited send → promise → exact match → $ recovered → audit", async ({
    browser,
  }) => {
    test.setTimeout(RUN_BUDGET_MS);
    const { gmailAddress } = requireSandbox();
    const context = await authedContext(browser, "manager");
    const page = await context.newPage();
    await page.goto("/");

    // Human-only prerequisites: both connections come from the app's OAuth
    // flows. Check before touching the sandbox so an unconnected tenant does
    // not leave orphans behind.
    const { items: integrations } = await api<{ items: Integration[] }>(page, "/integrations");
    const unconnected = ["qbo", "gmail"].filter(
      (provider) => integrations.find((i) => i.provider === provider)?.status !== "connected",
    );
    if (unconnected.length > 0) {
      skipLoudly(
        `the dev tenant has no connected ${unconnected.join(" or ")} integration ` +
          "(GET /integrations). A human must connect the QBO sandbox company and the tenant " +
          "Gmail mailbox through /integrations in the app before §17 can run.",
      );
    }

    const runStartedAt = Date.now();
    const before = await api<{ recovered_cents: number }>(page, "/dashboard");
    const amountCents = 100_000 + (Date.now() % 900_000); // $1,000.00–$9,999.99, unique per run
    const docNumber = stamp;
    let caseId = "";
    let outboundId = "";
    let inboundId = "";
    let paymentId = "";
    const promiseDate = isoDate(7);

    await test.step("1. overdue invoice imported from QuickBooks; case opens NEW → DIAGNOSING", async () => {
      state.session = await qboSession(requireQboSandboxCredentials());
      state.made.customer = await createQboCustomer(state.session, {
        name: `${stamp} Co`,
        email: gmailAddress,
      });
      // A prior, already-settled invoice+payment so diagnose_case_llm sees a
      // real (if thin) payment track record rather than a blank-slate
      // customer — a customer with zero history genuinely earns only
      // moderate LLM confidence for "forgetfulness" (correctly below the
      // tenant's floor), which starves this step of a diagnosed case to test.
      state.made.historyInvoice = await createOverdueQboInvoice(state.session, {
        customerId: state.made.customer.id,
        docNumber: `${docNumber}-h`,
        amountCents: 25_000,
        txnDate: isoDate(-120),
        dueDate: isoDate(-90),
        poReference: `PO-${stamp}-hist`,
      });
      state.made.historyPayment = await createQboPayment(state.session, {
        customerId: state.made.customer.id,
        invoiceId: state.made.historyInvoice.id,
        amountCents: 25_000,
        txnDate: isoDate(-87), // paid 3 days after due — a normal, on-time payer
      });

      state.made.invoice = await createOverdueQboInvoice(state.session, {
        customerId: state.made.customer.id,
        docNumber,
        amountCents,
        txnDate: isoDate(-60),
        dueDate: isoDate(-30),
        poReference: `PO-${stamp}`,
      });

      const triggered = await page.request.post(`${API_URL}/integrations/qbo/sync`, {
        headers: { Authorization: `Bearer ${await clerkToken(page)}` },
      });
      expect(triggered.status(), await triggered.text()).toBe(202);

      await expect
        .poll(
          async () => {
            const { items } = await api<{ items: CaseItem[] }>(page, "/cases");
            const mine = items.find((c) => c.invoice.number === docNumber);
            if (mine) caseId = mine.id;
            return mine?.state ?? null;
          },
          { timeout: SYNC_TO_CASE_MS, intervals: [15_000], message: `waiting for a case on ${docNumber}` },
        )
        .not.toBeNull();

      const detail = await api<CaseDetail>(page, `/cases/${caseId}`);
      expect(detail.invoice.amount_cents).toBe(amountCents);
      expect(detail.invoice.balance_cents).toBe(amountCents);
      expect(detail.customer.name).toBe(`${stamp} Co`);

      const trail = await auditFor(page, "collection_case", caseId);
      expect(trail.map((e) => e.action).slice(0, 2)).toEqual(["case_opened", "case_transition"]);
      expect(trail[0].after).toMatchObject({ state: "NEW", invoice_id: detail.invoice.id });
      expect(trail[1].before).toEqual({ state: "NEW" });
      expect(trail[1].after).toMatchObject({ state: "DIAGNOSING", event: "DIAGNOSED" });

      await page.goto("/cases");
      const row = page.getByTestId(`case-row-${caseId}`);
      await expect(row).toContainText(docNumber);
      await expect(row).toContainText(`${stamp} Co`);
      await expect(page.getByTestId(`balance-${caseId}`)).toHaveText(usd(amountCents));
      // Past NEW already; the draft may or may not have landed yet.
      await expect(page.getByTestId(`state-${caseId}`)).toHaveText(/^(DIAGNOSING|AWAITING_APPROVAL)$/);
    });

    await test.step("2. diagnosis lands: blocker + evidence links", async () => {
      await expect
        .poll(async () => (await api<CaseDetail>(page, `/cases/${caseId}`)).blocker_type, {
          timeout: DIAGNOSE_MS,
          intervals: [5_000],
          message: "waiting for diagnose_case to write a blocker",
        })
        .not.toBeNull();
      const detail = await api<CaseDetail>(page, `/cases/${caseId}`);
      expect(detail.blocker_confidence).toBeGreaterThan(0);
      expect(detail.evidence.length).toBeGreaterThan(0);
      for (const ref of detail.evidence) {
        expect(ref.entity).toBeTruthy();
        expect(ref.id).toBeTruthy();
      }
      const trail = await auditFor(page, "collection_case", caseId);
      const diagnosed = trail.find((e) => e.action === "case_diagnosed");
      expect(diagnosed?.actor_type).toBe("agent");
      expect(diagnosed?.after).toMatchObject({ blocker_type: detail.blocker_type });

      await page.goto(`/cases/${caseId}`);
      await expect(page.getByTestId("detail-blocker")).toHaveText(detail.blocker_type!);
      const evidence = page.getByTestId("detail-evidence");
      await expect(evidence).toBeVisible();
      await expect(page.getByTestId("evidence-0")).toBeVisible();
      expect(await evidence.locator("li").count()).toBe(detail.evidence.length);
    });

    await test.step("3. draft in the approval queue; a human edits one word and sends; the edit diff is recorded", async () => {
      await expect
        .poll(async () => (await api<CaseDetail>(page, `/cases/${caseId}`)).state, {
          timeout: DIAGNOSE_MS,
          intervals: [5_000],
          message: "waiting for draft_email to move the case to AWAITING_APPROVAL",
        })
        .toBe("AWAITING_APPROVAL");
      const detail = await api<CaseDetail>(page, `/cases/${caseId}`);
      expect(detail.draft).not.toBeNull();
      outboundId = detail.draft!.communication_id;
      const draftBody = detail.draft!.draft_body;
      expect(draftBody).toContain(docNumber);

      await page.goto("/approvals");
      await page.getByTestId(`approval-row-${caseId}`).click();
      await page.waitForURL(new RegExp(`/approvals\\?case=${caseId}$`));
      const facts = page.getByTestId("facts-panel");
      await expect(facts).toContainText(docNumber);
      await expect(facts).toContainText(usd(amountCents));
      const editor = page.getByTestId("draft-editor");
      await expect(editor).toHaveValue(draftBody);
      const marker = `E2E-EDIT-${Date.now()}`; // the one word the human adds
      await editor.fill(`${draftBody}\n${marker}\n`);
      await page.getByTestId("send-button").click();
      await expect(page.getByTestId(`approval-row-${caseId}`)).toHaveCount(0);

      await expect
        .poll(async () => (await api<CaseDetail>(page, `/cases/${caseId}`)).state)
        .toBe("CONTACTED");
      const sent = await api<CaseDetail>(page, `/cases/${caseId}`);
      expect(sent.draft?.sent_body).toContain(marker);
      expect(sent.draft?.sent_body).not.toBe(sent.draft?.draft_body);

      const decided = (await auditFor(page, "communication", outboundId)).find(
        (e) => e.action === "approval_decided",
      );
      expect(decided?.actor_type).toBe("user");
      expect(decided?.after).toMatchObject({ decision: "approved", was_edited: true });
      expect(Number(decided?.after?.chars_changed)).toBeGreaterThanOrEqual(marker.length);

      await page.goto(`/communications?case_id=${caseId}`);
      await expect(page.getByTestId(`thread-item-${outboundId}`)).toBeVisible();
      await expect(page.getByTestId(`edited-${outboundId}`)).toBeVisible();
    });

    await test.step("4. email delivers to the test mailbox; the customer replies in-thread with a promise", async () => {
      const sentAfter = Date.now() - 5 * 60_000;
      const message = await pollForGmailMessage(docNumber, { after: sentAfter, timeoutMs: MAIL_ARRIVAL_MS });
      expect(message, "expected the sent email to arrive in the test mailbox").not.toBeNull();
      expect(message!.subject).toContain(docNumber);
      const emailSent = (await auditFor(page, "communication", outboundId)).find(
        (e) => e.action === "email_sent",
      );
      expect(emailSent?.after?.gmail_message_id).toBeTruthy();

      const mailboxToken = await testMailboxAccessToken(requireGmailTestMailboxCredentials());
      const original = await fetchOriginalHeaders(mailboxToken, message!.id);
      await sendGmailReply(
        mailboxToken,
        message!.id,
        original,
        `Thanks for the reminder. We will pay invoice ${docNumber} in full by ${promiseDate}.`,
      );

      await expect
        .poll(
          async () => {
            const { items } = await api<{ items: AuditItem[] }>(
      page,
              "/audit?entity_type=communication&limit=100",
            );
            const ingested = items.find(
              (e) => e.action === "reply_ingested" && e.after?.case_id === caseId,
            );
            if (ingested) inboundId = ingested.entity_id;
            return ingested ?? null;
          },
          { timeout: REPLY_INGEST_MS, intervals: [10_000], message: "waiting for gmail_poll to ingest the reply" },
        )
        .not.toBeNull();

      await page.goto(`/communications?case_id=${caseId}`);
      await expect(page.getByTestId(`thread-item-${inboundId}`)).toBeVisible();
      await expect(page.getByTestId(`direction-${inboundId}`)).toHaveText("Inbound");
    });

    await test.step("5. reply classified PAYMENT_SCHEDULED; promise recorded with its date; case PROMISE_TO_PAY", async () => {
      await expect
        .poll(async () => (await api<CaseDetail>(page, `/cases/${caseId}`)).state, {
          timeout: DIAGNOSE_MS,
          intervals: [5_000],
          message: "waiting for classify → route → record_promise",
        })
        .toBe("PROMISE_TO_PAY");

      const inbound = await auditFor(page, "communication", inboundId);
      const classified = inbound.find((e) => e.action === "reply_classified");
      expect(classified?.actor_type).toBe("agent");
      expect(classified?.after).toMatchObject({ classification: "PAYMENT_SCHEDULED" });
      expect(inbound.find((e) => e.action === "reply_routed")?.after).toMatchObject({
        action: "enqueue_record_promise",
        case_id: caseId,
      });
      const { items: comms } = await api<{ items: Communication[] }>(
      page,
        `/communications?case_id=${caseId}`,
      );
      expect(comms.find((c) => c.id === inboundId)?.classification).toBe("PAYMENT_SCHEDULED");

      const caseTrail = await auditFor(page, "collection_case", caseId);
      const promised = caseTrail.find((e) => e.after?.event === "REPLY_PROMISE");
      expect(promised?.before).toEqual({ state: "CONTACTED" });

      await page.goto(`/communications?case_id=${caseId}`);
      await expect(page.getByTestId(`classification-${inboundId}`)).toContainText("PAYMENT_SCHEDULED");
      await page.goto(`/cases/${caseId}`);
      await expect(page.getByTestId("detail-state")).toHaveText("PROMISE_TO_PAY");
    });

    await test.step("6. payment recorded in QuickBooks; sync; exact match; case CLOSED", async () => {
      // Dated tomorrow on purpose: the attribution rule (engine/matching.py)
      // only credits $ recovered when the human's send strictly precedes the
      // payment DATE, and QBO dates carry no time of day.
      state.made.payment = await createQboPayment(state.session!, {
        customerId: state.made.customer!.id,
        invoiceId: state.made.invoice!.id,
        amountCents,
        txnDate: isoDate(1),
      });
      const triggered = await page.request.post(`${API_URL}/integrations/qbo/sync`, {
        headers: { Authorization: `Bearer ${await clerkToken(page)}` },
      });
      expect(triggered.status(), await triggered.text()).toBe(202);

      await expect
        .poll(async () => (await api<CaseDetail>(page, `/cases/${caseId}`)).state, {
          timeout: PAYMENT_TO_CLOSE_MS,
          intervals: [15_000],
          message: "waiting for qbo_sync to import the payment and match_payments to close the case",
        })
        .toBe("CLOSED");
      const closed = await api<CaseDetail>(page, `/cases/${caseId}`);
      expect(closed.invoice.balance_cents).toBe(0);

      const { items: matched } = await api<{ items: MatchedPayment[] }>(page, "/payments/matched");
      const mine = matched.find((p) => p.invoice.number === docNumber);
      expect(mine, "the payment must be in the matched history").toBeTruthy();
      expect(mine!.matched_by).toBe("exact");
      expect(mine!.amount_cents).toBe(amountCents);
      paymentId = mine!.id;
      const matchedEvent = (await auditFor(page, "payment", paymentId)).find(
        (e) => e.action === "payment_matched",
      );
      expect(matchedEvent?.after).toMatchObject({
        matched_by: "exact",
        amount_cents: amountCents,
        balance_cents: 0,
        matched_invoice_id: closed.invoice.id,
      });

      await page.goto("/payments");
      const row = page.getByTestId(`matched-row-${paymentId}`);
      await expect(row).toContainText(docNumber);
      await expect(row).toContainText("exact");
      await expect(row).toContainText(usd(amountCents));
    });

    await test.step("7. dashboard $ recovered increased by the invoice amount", async () => {
      const after = await api<{ recovered_cents: number }>(page, "/dashboard");
      expect(after.recovered_cents - before.recovered_cents).toBe(amountCents);
      const attributed = (await auditFor(page, "collection_case", caseId)).find(
        (e) => e.action === "recovery_attributed",
      );
      expect(attributed?.after).toMatchObject({ recovered_cents: amountCents, payment_id: paymentId });

      await page.goto("/");
      await expect(page.getByTestId("kpi-recovered")).toHaveText(usd(after.recovered_cents));
    });

    await test.step("8. every §17 step is in GET /audit for the case", async () => {
      const promiseId = (
        await api<{ items: AuditItem[] }>(page, "/audit?entity_type=promise_to_pay&limit=100")
      ).items.find((e) => e.action === "promise_recorded" && e.after?.case_id === caseId)?.entity_id;
      expect(promiseId, "promise_recorded must name this case").toBeTruthy();

      // audit_log.id is a bigserial: within one transaction `at` ties and id orders.
      const events = (
        await Promise.all([
          auditFor(page, "collection_case", caseId),
          auditFor(page, "communication", outboundId),
          auditFor(page, "communication", inboundId),
          auditFor(page, "promise_to_pay", promiseId!),
          auditFor(page, "payment", paymentId),
        ])
      )
        .flat()
        .sort((a, b) => Date.parse(a.at) - Date.parse(b.at) || Number(a.id) - Number(b.id));

      // Same contract as backend/tests/test_reconstruction.py: each step, in
      // this order, with this actor — the cursor only moves forward.
      const transition = (event: string) => (e: AuditItem) => e.after?.event === event;
      const steps: Array<[string, string, string, (e: AuditItem) => boolean]> = [
        ["open", "system", "case_opened", (e) => e.after?.state === "NEW"],
        ["open", "system", "case_transition", transition("DIAGNOSED")],
        ["diagnose", "agent", "case_diagnosed", () => true],
        ["draft", "agent", "draft_created", () => true],
        ["draft", "agent", "case_transition", transition("DRAFT_READY")],
        ["approve", "user", "approval_decided", (e) => e.after?.decision === "approved" && e.after?.was_edited === true],
        ["approve", "user", "case_transition", transition("SENT")],
        ["send", "system", "email_sent", (e) => Boolean(e.after?.gmail_message_id)],
        ["reply received", "system", "reply_ingested", (e) => e.after?.case_id === caseId],
        ["classify", "agent", "reply_classified", (e) => e.after?.classification === "PAYMENT_SCHEDULED"],
        ["classify", "system", "reply_routed", (e) => e.after?.action === "enqueue_record_promise"],
        ["promise recorded", "system", "case_transition", transition("REPLY_PROMISE")],
        ["promise recorded", "system", "promise_recorded", (e) => e.after?.promised_date === promiseDate],
        ["payment matched", "system", "payment_matched", (e) => e.after?.amount_cents === amountCents],
        ["payment matched", "system", "promise_kept", (e) => e.after?.status === "kept"],
        ["close", "system", "recovery_attributed", (e) => e.after?.recovered_cents === amountCents],
        ["close", "system", "case_transition", (e) => e.before?.state === "PROMISE_TO_PAY" && e.after?.state === "CLOSED"],
      ];
      let cursor = 0;
      for (const [step, actor, action, check] of steps) {
        const index = events.findIndex(
          (e, i) => i >= cursor && e.actor_type === actor && e.action === action && check(e),
        );
        const seen = events.slice(cursor).map((e) => `${e.actor_type}:${e.action}`);
        expect(
          index,
          `§17 step '${step}' missing: no ${actor} '${action}' event after position ${cursor} (seen: ${seen.join(", ")})`,
        ).toBeGreaterThanOrEqual(0);
        cursor = index + 1;
      }
      // The state chain is contiguous NEW → CLOSED with exactly the §10 events.
      const transitions = events.filter((e) => e.action === "case_transition" && e.entity_id === caseId);
      expect(transitions.map((t) => t.after?.event)).toEqual([
        "DIAGNOSED",
        "DRAFT_READY",
        "SENT",
        "REPLY_PROMISE",
        "PAID",
      ]);
      for (let i = 1; i < transitions.length; i++) {
        expect(transitions[i].before).toEqual({ state: transitions[i - 1].after?.state });
      }
      // Both imports (invoice, then payment) left their sync trace too.
      const syncs = (
        await api<{ items: AuditItem[] }>(page, "/audit?entity_type=integration&limit=100")
      ).items.filter((e) => e.action === "qbo_synced" && Date.parse(e.at) >= runStartedAt);
      expect(syncs.length).toBeGreaterThanOrEqual(2);

      await page.goto(`/audit?entity_type=collection_case&entity_id=${caseId}`);
      await expect(page.getByTestId("audit-table")).toBeVisible();
      const caseEvents = events.filter((e) => e.entity_id === caseId);
      for (const e of caseEvents) {
        await expect(page.getByTestId(`audit-row-${e.id}`)).toBeVisible();
      }
    });

    await context.close();
  });
});
