import { expect, test } from "../helpers/test";
import { api, apiRequest, auditFor, isoDate, signedIn, usd, type CaseDetail, type Signed } from "../helpers/api";
import { requireQboSandbox } from "../helpers/env";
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
import { sql } from "../helpers/db";

/**
 * Real QuickBooks data, end to end, without the LLM hop: a bookkeeper creates
 * a customer, an overdue invoice and later its payment IN the sandbox company;
 * the product syncs them, opens and rule-diagnoses the case, matches the
 * payment exactly and closes the case — every step visible on the screens.
 * acceptance.spec.ts (nightly) is the full §17 story with the mail loop; this
 * one runs in a few minutes on every machine with the sandbox credentials.
 */

const SYNC_MS = 4 * 60_000; // qbo_sync on demand: queued now, runs on the next worker pass
const JOB_MS = 2 * 60_000;

let s: Signed;
let session: QboSession | undefined;
const made: QboArtifacts = {};

test.describe.configure({ mode: "serial" });

test.describe("QuickBooks sandbox → sync → case → payment → closed", () => {
  test.beforeAll(async ({ browser }) => {
    const missing: string[] = [];
    for (const check of [requireQboSandbox, requireQboSandboxCredentials]) {
      try {
        check();
      } catch (error) {
        missing.push((error as Error).message);
      }
    }
    test.skip(missing.length > 0, `SKIPPED — ${missing.join("; ")}`);
    s = await signedIn(browser, "manager");
    const qbo = (await api<{ items: Array<{ provider: string; status: string }> }>(s.page, "/integrations")).items.find((i) => i.provider === "qbo");
    test.skip(qbo?.status !== "connected", "SKIPPED — the dev tenant has no connected QuickBooks (scripts/dev-local.sh connect-sandbox)");
  });
  test.afterAll(async () => {
    if (session) await cleanupQboArtifacts(session, made);
    // The synced mirror rows for this run's customer; audit stays (append-only).
    if (made.customer) {
      const ids = sql(`select id from customers where tenant_id = '${s.tenantId}' and qbo_id = '${made.customer.id}'`).split("\n").filter(Boolean);
      if (ids.length) {
        const { deleteSeededCustomers } = await import("../helpers/db");
        deleteSeededCustomers(ids);
      }
    }
    await s?.context.close();
  });

  test("an overdue invoice created in QuickBooks reaches the product, opens a diagnosed case, and its QuickBooks payment closes it", async () => {
    test.setTimeout(SYNC_MS * 2 + JOB_MS * 3);
    const { page } = s;
    const stamp = `e2e-${Date.now()}`;
    const amountCents = 100_000 + (Date.now() % 900_000);
    session = await qboSession(requireQboSandboxCredentials());
    made.customer = await createQboCustomer(session, { name: `${stamp} Co`, email: `${stamp}@example.invalid` });
    made.invoice = await createOverdueQboInvoice(session, {
      customerId: made.customer.id,
      docNumber: stamp,
      amountCents,
      txnDate: isoDate(-45),
      dueDate: isoDate(-15),
      poReference: `PO-${stamp}`,
    });

    await test.step("sync: the invoice and customer appear in the product as synced from QuickBooks", async () => {
      expect((await apiRequest(page, "POST", "/integrations/qbo/sync")).status()).toBe(202);
      let invoiceId = "";
      await expect
        .poll(async () => {
          const { items } = await api<{ items: Array<{ id: string; number: string; balance_cents: number; customer_name: string }> }>(page, "/invoices?limit=100");
          const mine = items.find((i) => i.number === stamp);
          if (mine) invoiceId = mine.id;
          return mine?.balance_cents ?? null;
        }, { timeout: SYNC_MS, intervals: [2_000], message: "waiting for qbo_sync to import the invoice" })
        .toBe(amountCents);
      await page.goto(`/invoices/${invoiceId}`);
      await expect(page.getByRole("heading", { name: `Invoice ${stamp}` })).toBeVisible();
      await expect(page.getByText(`${stamp} Co`).first()).toBeVisible();
      await expect(page.getByTestId("detail-balance")).toHaveText(usd(amountCents));
      await expect(page.getByTestId("detail-days-overdue")).toHaveText("15 days overdue");
      await expect(page.getByTestId("timeline-event-0")).toContainText(`Invoice ${stamp} created in QuickBooks`);
      await expect(page.getByTestId("timeline-event-1")).toContainText("Synced from QuickBooks");
      const synced = (await api<{ items: Array<{ action: string; after: Record<string, unknown> | null }> }>(page, "/audit?entity_type=integration&limit=20")).items.find((e) => e.action === "qbo_synced");
      expect(synced).toBeTruthy();
    });

    let caseId = "";
    await test.step("open + diagnose: the case opens for the synced invoice and the PO on the invoice is read from QuickBooks", async () => {
      const invoiceId = sql(`select id from invoices where tenant_id = '${s.tenantId}' and number = '${stamp}'`);
      expect(sql(`select po_reference from invoices where id = '${invoiceId}'`)).toBe(`PO-${stamp}`);
      sql(`insert into jobs (tenant_id, kind, payload) values ('${s.tenantId}', 'open_cases', '{}')`);
      await expect
        .poll(async () => {
          const { items } = await api<{ items: CaseDetail[] }>(page, "/cases?limit=500");
          const mine = items.find((c) => c.invoice.number === stamp);
          if (mine) caseId = mine.id;
          return mine?.state ?? null;
        }, { timeout: JOB_MS, intervals: [1_000], message: "waiting for open_cases" })
        .toBe("DIAGNOSING");
      await page.goto(`/cases/${caseId}`);
      await expect(page.getByRole("heading", { name: `Case ${stamp}` })).toBeVisible();
      await expect(page.getByTestId("detail-balance")).toHaveText(usd(amountCents));
      // With a PO present and no history, no rule fires: the LLM half owns the diagnosis (not asserted here).
      expect(sql(`select count(*) from risk_scores where case_id = '${caseId}'`)).toBe("1");
    });

    await test.step("pay in QuickBooks: the payment syncs, matches the invoice exactly (QBO's own linkage) and closes the case", async () => {
      made.payment = await createQboPayment(session!, { customerId: made.customer!.id, invoiceId: made.invoice!.id, amountCents, txnDate: isoDate(0) });
      expect((await apiRequest(page, "POST", "/integrations/qbo/sync")).status()).toBe(202);
      let paymentId = "";
      await expect
        .poll(async () => {
          const rows = sql(`select id from payments where tenant_id = '${s.tenantId}' and qbo_id = '${made.payment!.id}'`);
          paymentId = rows;
          return rows || null;
        }, { timeout: SYNC_MS, intervals: [2_000], message: "waiting for qbo_sync to import the payment" })
        .not.toBeNull();
      sql(`insert into jobs (tenant_id, kind, payload) values ('${s.tenantId}', 'match_payments', '{}')`);
      await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${caseId}`)).state, { timeout: JOB_MS, intervals: [1_000] }).toBe("CLOSED");
      const closed = await api<CaseDetail>(page, `/cases/${caseId}`);
      expect(closed.invoice.balance_cents).toBe(0);
      const matched = (await auditFor(page, "payment", paymentId)).find((e) => e.action === "payment_matched");
      expect(matched?.after).toMatchObject({ matched_by: "exact", amount_cents: amountCents, balance_cents: 0 });
      // Never chased by a human-approved email → nothing attributed to the AI.
      expect((await auditFor(page, "collection_case", caseId)).find((e) => e.action === "recovery_attributed")?.after).toMatchObject({ recovered_cents: 0 });

      await page.goto("/payments");
      const row = page.getByTestId(`matched-row-${paymentId}`);
      await expect(row).toContainText(stamp);
      await expect(row).toContainText("exact");
      await expect(row).toContainText(usd(amountCents));
      await page.goto(`/invoices?bucket=0-30`);
      await expect(page.getByTestId(`invoice-row-${closed.invoice.id}`)).toHaveCount(0); // settled: in no bucket
      await page.goto(`/invoices/${closed.invoice.id}`);
      await expect(page.getByTestId("detail-days-overdue")).toHaveText("Settled");
      await expect(page.getByText("CLOSED")).toBeVisible();
    });
  });
});
