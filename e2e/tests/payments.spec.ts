import { execFileSync } from "node:child_process";
import { expect, test, type Page } from "@playwright/test";
import { API_URL } from "../helpers/env";
import { authedContext } from "../helpers/session";

/**
 * Payments screen (#63): the unmatched queue with candidate invoices inline,
 * a manual match through the UI, and the matched history below.
 *
 * Every test seeds its own rows straight into Postgres (unique `e2e-<ts>`
 * data in the signed-in user's tenant) so the queue is never empty and the
 * exact matcher (#58) cannot steal the payment: two open invoices with the
 * same balance, or a partial amount, are exactly what it leaves for a human.
 */
const DATABASE_URL = process.env.DATABASE_URL ?? "postgresql://app:app@localhost:5433/keptcash";

type Candidate = { id: string; number: string; balance_cents: number; due_date: string };
type Unmatched = {
  id: string;
  amount_cents: number;
  customer: { id: string; name: string } | null;
  candidates: Candidate[];
};
type CaseDetail = { id: string; state: string; invoice: { id: string; balance_cents: number } };

// Independent of frontend/lib/money.ts on purpose (layered check).
function usd(cents: number): string {
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(cents / 100);
}

function sql(statements: string): void {
  execFileSync("psql", [DATABASE_URL, "-Atq", "-v", "ON_ERROR_STOP=1", "-c", statements], {
    encoding: "utf8",
  });
}

type Seed = {
  customerName: string;
  paymentId: string;
  invoices: Array<{ id: string; number: string; caseId: string }>;
};

/** One customer, one open invoice (with a NEW case) per balance, one unmatched payment. */
function seed(tenantId: string, balances: number[], amountCents: number): Seed {
  const tag = `e2e-${Date.now()}`;
  const customerId = crypto.randomUUID();
  const paymentId = crypto.randomUUID();
  const invoices = balances.map((_, i) => ({
    id: crypto.randomUUID(),
    number: `${tag}-${i + 1}`,
    caseId: crypto.randomUUID(),
  }));
  const invoiceRows = invoices
    .map(
      (inv, i) => `
      insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents, balance_cents,
                            issued_date, due_date, status, synced_at)
      values ('${inv.id}', '${tenantId}', '${customerId}', 'i-${inv.id}', '${inv.number}',
              ${balances[i]}, ${balances[i]}, '2026-01-01', '2026-02-01', 'Open', now());
      insert into collection_cases (id, tenant_id, invoice_id, blocker_type)
      values ('${inv.caseId}', '${tenantId}', '${inv.id}', 'forgetfulness');`,
    )
    .join("\n");
  sql(`
    insert into customers (id, tenant_id, qbo_id, name, synced_at)
    values ('${customerId}', '${tenantId}', 'c-${customerId}', '${tag} Co', now());
    ${invoiceRows}
    insert into payments (id, tenant_id, customer_id, qbo_id, amount_cents, received_date, payload, synced_at)
    values ('${paymentId}', '${tenantId}', '${customerId}', 'p-${paymentId}', ${amountCents},
            '2026-02-20', '{"LinkedTxn": []}', now());
  `);
  return { customerName: `${tag} Co`, paymentId, invoices };
}

async function clerkToken(page: Page): Promise<string> {
  await page.waitForFunction(() => {
    const w = window as unknown as { Clerk?: { session?: unknown } };
    return Boolean(w.Clerk?.session);
  });
  const token = await page.evaluate(async () => {
    const w = window as unknown as {
      Clerk?: { session?: { getToken(): Promise<string | null> } };
    };
    return (await w.Clerk?.session?.getToken()) ?? null;
  });
  expect(token, "expected a Clerk session token").toBeTruthy();
  return token as string;
}

async function api<T>(page: Page, token: string, path: string): Promise<T> {
  const res = await page.request.get(`${API_URL}${path}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(res.ok(), await res.text()).toBe(true);
  return (await res.json()) as T;
}

async function signedIn(browser: Parameters<typeof authedContext>[0]) {
  const context = await authedContext(browser, "staff");
  const page = await context.newPage();
  await page.goto("/");
  const token = await clerkToken(page);
  const { tenant_id } = await api<{ tenant_id: string }>(page, token, "/me");
  return { context, page, token, tenantId: tenant_id };
}

test.describe("payments", () => {
  test("ambiguous payment lists its candidates; picking one closes the case (full match)", async ({
    browser,
  }) => {
    const { context, page, token, tenantId } = await signedIn(browser);
    // Two open invoices with the same balance: the exact matcher must leave this one alone.
    const s = seed(tenantId, [12345, 12345], 12345);
    const [target, other] = s.invoices;

    await page.goto("/payments");
    await expect(page.getByRole("heading", { name: "Payments" })).toBeVisible();
    const row = page.getByTestId(`payment-row-${s.paymentId}`);
    await expect(row).toContainText(s.customerName);
    await expect(row).toContainText(usd(12345));

    // The candidates on screen are the API's candidates, number and balance included.
    const queued = (await api<{ items: Unmatched[] }>(page, token, "/payments/unmatched")).items;
    const mine = queued.find((p) => p.id === s.paymentId);
    expect(mine?.candidates.map((c) => c.id).sort()).toEqual([target.id, other.id].sort());
    for (const c of mine!.candidates) {
      const button = page.getByTestId(`candidate-${s.paymentId}-${c.id}`);
      await expect(button).toContainText(c.number);
      await expect(button).toContainText(usd(c.balance_cents));
    }

    await page.getByTestId(`candidate-${s.paymentId}-${target.id}`).click();
    // The row leaves the queue and lands in the history table.
    await expect(row).toHaveCount(0);
    const history = page.getByTestId(`matched-row-${s.paymentId}`);
    await expect(history).toContainText(target.number);
    await expect(history).toContainText("human");

    // Layered: the server closed the case and settled the invoice; the other one is untouched.
    await expect
      .poll(async () => (await api<CaseDetail>(page, token, `/cases/${target.caseId}`)).state)
      .toBe("CLOSED");
    expect((await api<CaseDetail>(page, token, `/cases/${target.caseId}`)).invoice.balance_cents).toBe(0);
    const untouched = await api<CaseDetail>(page, token, `/cases/${other.caseId}`);
    expect(untouched.state).toBe("NEW");
    expect(untouched.invoice.balance_cents).toBe(12345);
    const stillQueued = (await api<{ items: Unmatched[] }>(page, token, "/payments/unmatched")).items;
    expect(stillQueued.some((p) => p.id === s.paymentId)).toBe(false);

    await context.close();
  });

  test("partial payment reduces the balance and leaves the case open", async ({ browser }) => {
    const { context, page, token, tenantId } = await signedIn(browser);
    const s = seed(tenantId, [12345], 5000);
    const [target] = s.invoices;

    await page.goto("/payments");
    await page.getByTestId(`candidate-${s.paymentId}-${target.id}`).click();
    await expect(page.getByTestId(`payment-row-${s.paymentId}`)).toHaveCount(0);

    await expect
      .poll(async () => (await api<CaseDetail>(page, token, `/cases/${target.caseId}`)).invoice.balance_cents)
      .toBe(7345);
    expect((await api<CaseDetail>(page, token, `/cases/${target.caseId}`)).state).toBe("NEW");

    await context.close();
  });

  test("API errors surface verbatim: matching a stale row shows the 409 detail", async ({ browser }) => {
    const { context, page, token, tenantId } = await signedIn(browser);
    const s = seed(tenantId, [12345, 12345], 12345);
    const [target] = s.invoices;

    await page.goto("/payments");
    await expect(page.getByTestId(`payment-row-${s.paymentId}`)).toBeVisible();
    // Someone else matches it first, straight through the API.
    const res = await page.request.post(`${API_URL}/payments/${s.paymentId}/match`, {
      headers: { Authorization: `Bearer ${token}`, "Idempotency-Key": crypto.randomUUID() },
      data: { invoice_id: target.id },
    });
    expect(res.ok(), await res.text()).toBe(true);

    await page.getByTestId(`candidate-${s.paymentId}-${target.id}`).click();
    const error = page.getByTestId(`match-error-${s.paymentId}`);
    await expect(error).toContainText("409");
    await expect(error).toContainText("already_matched");
    // The row stays until the server says it is gone.
    await expect(page.getByTestId(`payment-row-${s.paymentId}`)).toBeVisible();

    await context.close();
  });
});
