import { expect, test } from "../helpers/test";
import { api, auditFor, isoDate, signedIn, usd, type AuditItem, type CaseDetail, type Signed } from "../helpers/api";
import { sql } from "../helpers/db";
import { Seed } from "../helpers/seed";

/**
 * One case, cradle to grave, as the AR team lives it — every row it creates,
 * reads, updates and closes, checked in the database after each step:
 *
 *   synced invoice → open_cases → rule diagnosis → (LLM stand-in) draft →
 *   staff edits + sends → customer reply → promise → payment matched →
 *   CLOSED, $ recovered on the dashboard and analytics → the whole history
 *   reconstructs from audit_log alone.
 *
 * It is planning pack §17 with the two external hops replaced by their
 * stand-ins (the draft the LLM would write; the reply Gmail/Nylas would
 * ingest) and the payment posted the way QBO's sync mirrors it, so it runs
 * deterministically on every machine. acceptance.spec.ts is the same story
 * against the real sandboxes.
 */

const JOB_MS = 120_000;
// 500ms: sampling lag on top of the worker's 5s pass, nothing more.
const POLL = { timeout: JOB_MS, intervals: [500] };

let staff: Signed;
let manager: Signed;
let seed: Seed;

test.describe.configure({ mode: "serial" });

test.describe("a case's full lifecycle", () => {
  test.beforeAll(async ({ browser }) => {
    staff = await signedIn(browser, "staff");
    manager = await signedIn(browser, "manager");
    seed = new Seed(staff.tenantId);
  });
  test.afterAll(async () => {
    seed.cleanup();
    await staff.context.close();
    await manager.context.close();
  });

  test("create → read → update → close, with every row and screen checked along the way", async () => {
    test.setTimeout(JOB_MS * 4);
    const { page } = staff;
    const amount = 74_500_00; // the planning pack's $74,500 example
    const customer = seed.customer({ name: `${seed.stamp} Acme Ltd`, terms: "Net 30" });
    const invoice = seed.invoice(customer.id, { amountCents: amount, dueDaysAgo: 42, poReference: null, qboId: `qbo-${seed.tag()}` });
    const qboId = sql(`select qbo_id from invoices where id = '${invoice.id}'`);
    let caseId = "";
    let draftId = "";
    let inboundId = "";
    let paymentId = "";
    let promiseId = "";
    const before = await api<{ recovered_cents: number }>(page, "/dashboard");

    await test.step("CREATE: the synced invoice shows up; the engine opens and diagnoses its case", async () => {
      await page.goto("/invoices?bucket=31-60");
      const row = page.getByTestId(`invoice-row-${invoice.id}`);
      await expect(row).toContainText(customer.name);
      await expect(page.getByTestId(`balance-${invoice.id}`)).toHaveText(usd(amount));
      await expect(row).toContainText("—"); // no case yet

      seed.job("open_cases");
      await expect
        .poll(async () => {
          const { items } = await api<{ items: CaseDetail[] }>(page, "/cases?limit=500");
          const mine = items.find((c) => c.invoice.id === invoice.id);
          if (mine) caseId = mine.id;
          return mine?.blocker_type ?? null;
        }, POLL)
        .toBe("missing_po");
      expect(sql(`select state, break_count, recovered_cents from collection_cases where id = '${caseId}'`)).toBe("DIAGNOSING|0|0");
      expect(sql(`select count(*) from risk_scores where case_id = '${caseId}'`)).toBe("1");
    });

    await test.step("READ: the case, its evidence and the invoice agree on every screen", async () => {
      await page.goto("/cases?state=DIAGNOSING");
      await page.getByTestId(`case-row-${caseId}`).click();
      await page.waitForURL(new RegExp(`/cases/${caseId}$`));
      await expect(page.getByTestId("detail-blocker")).toHaveText("missing_po");
      await expect(page.getByTestId("detail-balance")).toHaveText(usd(amount));
      await expect(page.getByText("Missing or wrong PO reference on the invoice.")).toBeVisible();
      await page.getByTestId("evidence-0").getByRole("link").click();
      await page.waitForURL(new RegExp(`/invoices/${invoice.id}$`));
      await expect(page.getByText("DIAGNOSING")).toBeVisible();
      await expect(page.getByText("missing_po")).toBeVisible();
    });

    await test.step("UPDATE: the draft lands (LLM stand-in) and a staffer edits it and clicks Send", async () => {
      // Exactly what draft_email writes once the LLM answers: the outbound row and DRAFT_READY.
      draftId = seed.communication(caseId, {
        direction: "outbound",
        draftBody: `Subject: Invoice ${invoice.number} — PO reference needed\n\nHi ${customer.name}, invoice ${invoice.number} for ${usd(amount)} carries no PO reference. Please send the corrected PO so it can be processed.`,
      });
      sql(`select set_config('app.state_transition', '1', true);
           update collection_cases set state = 'AWAITING_APPROVAL' where id = '${caseId}';
           insert into audit_log (tenant_id, actor_type, action, entity_type, entity_id, before, after)
           values ('${staff.tenantId}', 'agent', 'case_transition', 'collection_case', '${caseId}',
                   '{"state": "DIAGNOSING"}', '{"state": "AWAITING_APPROVAL", "event": "DRAFT_READY"}')`);

      await page.goto("/cases?state=AWAITING_APPROVAL");
      await expect(page.getByTestId(`case-row-${caseId}`)).toContainText("Review draft");
      await page.goto(`/approvals?case=${caseId}`);
      await expect(page.getByTestId("facts-panel")).toContainText(usd(amount));
      await expect(page.getByTestId("facts-panel")).toContainText("missing_po");
      const editor = page.getByTestId("draft-editor");
      const original = await editor.inputValue();
      await editor.fill(`${original}\n\nThanks,\nThe AR team`);
      await page.getByTestId("send-button").click();
      await expect(page.getByTestId(`approval-row-${caseId}`)).toHaveCount(0);

      await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${caseId}`)).state).toBe("CONTACTED");
      expect(sql(`select decision, was_edited from approvals where case_id = '${caseId}'`)).toBe("approved|t");
      expect(sql(`select sent_body like '%The AR team' from communications where id = '${draftId}'`)).toBe("t");
      await page.goto("/cases?state=CONTACTED");
      await expect(page.getByTestId(`case-row-${caseId}`)).toContainText("Awaiting reply");
    });

    await test.step("UPDATE: the customer replies with a promise (reply stand-in) and the engine records it", async () => {
      const promisedDate = isoDate(7);
      // What gmail_poll/nylas_poll store, then what the classifier extracts.
      inboundId = seed.communication(caseId, { direction: "inbound", sentBody: `Apologies — corrected PO attached. We will pay ${usd(amount)} by ${promisedDate}.`, classification: "PAYMENT_SCHEDULED", confidence: 0.93 });
      seed.job("record_promise", { case_id: caseId, communication_id: inboundId, promised_date: promisedDate, promised_amount_cents: amount });
      await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${caseId}`)).state, POLL).toBe("PROMISE_TO_PAY");
      promiseId = sql(`select id from promises_to_pay where case_id = '${caseId}'`);
      expect(sql(`select amount_cents, promised_date, status from promises_to_pay where id = '${promiseId}'`)).toBe(`${amount}|${promisedDate}|open`);

      await page.goto(`/communications?case_id=${caseId}`);
      await expect(page.getByTestId(`edited-${draftId}`)).toBeVisible();
      await expect(page.getByTestId(`classification-${inboundId}`)).toContainText("PAYMENT_SCHEDULED");
      await page.goto("/cases?state=PROMISE_TO_PAY");
      await expect(page.getByTestId(`case-row-${caseId}`)).toContainText("Watching promise");
    });

    await test.step("CLOSE: the payment arrives from QuickBooks, matches exactly, keeps the promise, closes the case and counts the dollars", async () => {
      // Dated tomorrow: attribution needs the send strictly before the payment date.
      paymentId = seed.payment({ customerId: customer.id, amountCents: amount, receivedDate: isoDate(1), payload: { LinkedTxn: [{ TxnType: "Invoice", TxnId: qboId }] } });
      seed.job("match_payments");
      await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${caseId}`)).state, POLL).toBe("CLOSED");
      expect(sql(`select balance_cents from invoices where id = '${invoice.id}'`)).toBe("0");
      expect(sql(`select matched_by, matched_invoice_id from payments where id = '${paymentId}'`)).toBe(`exact|${invoice.id}`);
      expect(sql(`select status from promises_to_pay where id = '${promiseId}'`)).toBe("kept");
      expect(sql(`select recovered_cents, closed_at is not null from collection_cases where id = '${caseId}'`)).toBe(`${amount}|t`);

      const after = await api<{ recovered_cents: number }>(page, "/dashboard");
      expect(after.recovered_cents - before.recovered_cents).toBeGreaterThanOrEqual(amount);
      await page.goto("/");
      await expect(page.getByTestId("kpi-recovered")).toHaveText(usd(after.recovered_cents));
      await page.goto("/payments");
      await expect(page.getByTestId(`matched-row-${paymentId}`)).toContainText("exact");
      await page.goto(`/invoices/${invoice.id}`);
      await expect(page.getByTestId("detail-days-overdue")).toHaveText("Settled");
      await expect(page.getByText("CLOSED")).toBeVisible();
      await page.goto("/analytics");
      const analytics = await api<{ recovered_cents: number; cases_by_state: Record<string, number> }>(page, "/analytics");
      await expect(page.getByTestId("recovered-total")).toHaveText(usd(analytics.recovered_cents));
      await expect(page.getByTestId("cases-CLOSED")).toHaveText(String(analytics.cases_by_state.CLOSED));
    });

    await test.step("HISTORY: the manager reconstructs the whole lifecycle from the audit log alone", async () => {
      const mp = manager.page;
      const events = (
        await Promise.all([
          auditFor(mp, "collection_case", caseId),
          auditFor(mp, "communication", draftId),
          auditFor(mp, "promise_to_pay", promiseId),
          auditFor(mp, "payment", paymentId),
        ])
      )
        .flat()
        .sort((a, b) => Date.parse(a.at) - Date.parse(b.at) || a.id - b.id);
      const steps: Array<[actor: string, action: string, check: (e: AuditItem) => boolean]> = [
        ["system", "case_opened", (e) => e.after?.state === "NEW"],
        ["system", "case_transition", (e) => e.after?.event === "DIAGNOSED"],
        ["system", "case_diagnosed", (e) => e.after?.blocker_type === "missing_po"],
        ["agent", "case_transition", (e) => e.after?.event === "DRAFT_READY"],
        ["user", "approval_decided", (e) => e.after?.decision === "approved" && e.after?.was_edited === true],
        ["user", "case_transition", (e) => e.after?.event === "SENT"],
        ["system", "case_transition", (e) => e.after?.event === "REPLY_PROMISE"],
        ["system", "promise_recorded", (e) => e.after?.amount_cents === amount],
        ["system", "payment_matched", (e) => e.after?.matched_by === "exact" && e.after?.balance_cents === 0],
        ["system", "promise_kept", (e) => e.after?.status === "kept"],
        ["system", "recovery_attributed", (e) => e.after?.recovered_cents === amount],
        ["system", "case_transition", (e) => e.before?.state === "PROMISE_TO_PAY" && e.after?.state === "CLOSED"],
      ];
      let cursor = 0;
      for (const [actor, action, check] of steps) {
        const index = events.findIndex((e, i) => i >= cursor && e.actor_type === actor && e.action === action && check(e));
        expect(index, `missing ${actor} '${action}' after position ${cursor} (seen: ${events.slice(cursor).map((e) => `${e.actor_type}:${e.action}`).join(", ")})`).toBeGreaterThanOrEqual(0);
        cursor = index + 1;
      }
      const chain = events.filter((e) => e.action === "case_transition" && e.entity_id === caseId);
      expect(chain.map((t) => t.after?.event)).toEqual(["DIAGNOSED", "DRAFT_READY", "SENT", "REPLY_PROMISE", "PAID"]);
      for (let i = 1; i < chain.length; i++) expect(chain[i].before).toEqual({ state: chain[i - 1].after?.state });

      await mp.goto(`/audit?entity_type=collection_case&entity_id=${caseId}`);
      for (const e of chain) await expect(mp.getByTestId(`audit-row-${e.id}`)).toBeVisible();
      // Append-only: nothing in the app can touch history (the DB trigger, proven from the outside).
      let error = "";
      try {
        sql(`delete from audit_log where entity_id = '${caseId}'`);
      } catch (e) {
        error = (e as Error).message;
      }
      expect(error).toContain("append-only");
      expect(Number(sql(`select count(*) from audit_log where entity_id = '${caseId}'`))).toBe(chain.length + 3);
    });
  });
});
