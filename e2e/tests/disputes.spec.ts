import { expect, test, type Page } from "@playwright/test";
import { deleteSeededCustomers, sql } from "../helpers/db";
import { API_URL } from "../helpers/env";
import { authedContext, clerkToken } from "../helpers/session";

/**
 * Disputes screen (#30): the open-disputes queue, prepared side-by-side
 * context, and the manager-only resolve form.
 *
 * Every test seeds its own case straight into Postgres, already in DISPUTED
 * with an open dispute row (unique `e2e-<ts>` tag), so the queue is never
 * empty and never depends on the real reply pipeline having run.
 */

type CaseDetail = { id: string; state: string };
type Dispute = { id: string; case_id: string; resolution: string | null; outcome_amount_cents: number | null };

type Seed = { caseId: string; disputeId: string; reason: string };

const seeded: string[] = [];

/** One customer, one invoice, one case seeded straight into DISPUTED with an open dispute. */
function seedDispute(tenantId: string): Seed {
  const tag = `e2e-${Date.now()}`;
  const customerId = crypto.randomUUID();
  seeded.push(customerId);
  const invoiceId = crypto.randomUUID();
  const caseId = crypto.randomUUID();
  const disputeId = crypto.randomUUID();
  const reason = `${tag} claims the shipment was short.`;
  sql(`
    insert into customers (id, tenant_id, qbo_id, name, terms, synced_at)
    values ('${customerId}', '${tenantId}', 'c-${customerId}', '${tag} Co', 'Net 30', now());
    insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents, balance_cents,
                          issued_date, due_date, status, synced_at)
    values ('${invoiceId}', '${tenantId}', '${customerId}', 'i-${invoiceId}', '${tag}',
            50000, 50000, '2026-01-01', '2026-02-01', 'Open', now());
    insert into collection_cases (id, tenant_id, invoice_id, state)
    values ('${caseId}', '${tenantId}', '${invoiceId}', 'DISPUTED');
    insert into disputes (id, tenant_id, case_id, reason_claimed)
    values ('${disputeId}', '${tenantId}', '${caseId}', '${reason}');
  `);
  return { caseId, disputeId, reason };
}

async function api<T>(page: Page, token: string, path: string): Promise<T> {
  const res = await page.request.get(`${API_URL}${path}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(res.ok(), await res.text()).toBe(true);
  return (await res.json()) as T;
}

async function signedIn(browser: Parameters<typeof authedContext>[0], role: "staff" | "manager") {
  const context = await authedContext(browser, role);
  const page = await context.newPage();
  await page.goto("/");
  const token = await clerkToken(page);
  const { tenant_id } = await api<{ tenant_id: string }>(page, token, "/me");
  return { context, page, token, tenantId: tenant_id };
}

test.describe("disputes", () => {
  test.afterAll(() => deleteSeededCustomers(seeded));

  test("staff sees the seeded dispute read-only; no resolve form", async ({ browser }) => {
    const { context, page, tenantId } = await signedIn(browser, "staff");
    const s = seedDispute(tenantId);

    await page.goto(`/disputes?dispute=${s.disputeId}`);
    await expect(page.getByRole("heading", { name: "Disputes" })).toBeVisible();
    const row = page.getByTestId(`dispute-row-${s.disputeId}`);
    await expect(row).toContainText(s.reason);

    const detail = page.getByTestId("dispute-detail");
    await expect(detail).toContainText(s.reason);
    await expect(page.getByTestId("staff-read-only")).toBeVisible();
    await expect(page.getByTestId("resolve-button")).toHaveCount(0);

    await context.close();
  });

  test("manager resolves via the form: dispute carries the resolution and the case resumes", async ({
    browser,
  }) => {
    const { context, page, token, tenantId } = await signedIn(browser, "manager");
    const s = seedDispute(tenantId);

    await page.goto(`/disputes?dispute=${s.disputeId}`);
    await expect(page.getByTestId(`dispute-row-${s.disputeId}`)).toBeVisible();
    await expect(page.getByTestId("resolve-button")).toBeDisabled();

    const resolutionText = `Investigated: shipment count confirmed correct ${Date.now()}`;
    await page.getByTestId("resolution-text").fill(resolutionText);
    await page.getByTestId("outcome-amount").fill("0");
    await page.getByTestId("resolve-button").click();

    // Optimistic: the dispute leaves the open queue.
    await expect(page.getByTestId(`dispute-row-${s.disputeId}`)).toHaveCount(0);

    // Layered: the server recorded the resolution and resumed the case.
    await expect
      .poll(async () => (await api<CaseDetail>(page, token, `/cases/${s.caseId}`)).state)
      .toBe("CONTACTED");
    const resolved = await api<Dispute>(page, token, `/disputes/${s.disputeId}`);
    expect(resolved.resolution).toBe(resolutionText);
    expect(resolved.outcome_amount_cents).toBe(0);

    await context.close();
  });

  test("manager can escalate instead of resuming", async ({ browser }) => {
    const { context, page, token, tenantId } = await signedIn(browser, "manager");
    const s = seedDispute(tenantId);

    await page.goto(`/disputes?dispute=${s.disputeId}`);
    await page.getByTestId("resolution-text").fill(`Unresolved, escalating ${Date.now()}`);
    await page.getByTestId("outcome-amount").fill("0");
    await page.getByTestId("escalate-checkbox").check();
    await page.getByTestId("resolve-button").click();

    await expect(page.getByTestId(`dispute-row-${s.disputeId}`)).toHaveCount(0);
    await expect
      .poll(async () => (await api<CaseDetail>(page, token, `/cases/${s.caseId}`)).state)
      .toBe("HUMAN_REVIEW");

    await context.close();
  });
});
