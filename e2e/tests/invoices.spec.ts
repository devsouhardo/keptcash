import { expect, test, type Page } from "@playwright/test";
import { API_URL } from "../helpers/env";
import { authedContext } from "../helpers/session";

type InvoiceListItem = {
  id: string;
  number: string;
  customer_name: string;
  amount_cents: number;
  balance_cents: number;
  due_date: string;
  days_overdue: number;
  bucket: string | null;
  status: string;
  blocker: string | null;
  case_state: string | null;
};

type TimelineEvent = { at: string; kind: string; summary: string; ref: string | null };

type InvoiceDetail = InvoiceListItem & {
  issued_date: string;
  po_reference: string | null;
  customer: { id: string; name: string; terms: string | null };
  timeline: TimelineEvent[];
};

// Independent of the app's frontend/lib/money.ts on purpose: a layered check
// should catch a bug in that util, not launder it through a shared function.
function usd(cents: number): string {
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(cents / 100);
}

async function clerkToken(page: Page): Promise<string> {
  // Clerk hydrates client-side; the session is not on window immediately.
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

async function fetchInvoices(page: Page, token: string): Promise<InvoiceListItem[]> {
  const res = await page.request.get(`${API_URL}/invoices`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(res.ok(), await res.text()).toBe(true);
  const body = (await res.json()) as { items: InvoiceListItem[] };
  return body.items;
}

async function fetchInvoice(page: Page, token: string, id: string): Promise<InvoiceDetail> {
  const res = await page.request.get(`${API_URL}/invoices/${id}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(res.ok(), await res.text()).toBe(true);
  return (await res.json()) as InvoiceDetail;
}

test.describe("invoices", () => {
  test("list renders synced rows matching the live API", async ({ browser }) => {
    const context = await authedContext(browser);
    const page = await context.newPage();
    await page.goto("/");
    const token = await clerkToken(page);
    const items = await fetchInvoices(page, token);

    await page.goto("/invoices");
    await expect(page.getByRole("heading", { name: "Invoices" })).toBeVisible();

    if (items.length === 0) {
      // Fresh CI database: no QBO connection, no synced invoices. The empty
      // state must point at Integrations, never render a table pretending
      // there is data.
      const empty = page.getByTestId("invoices-empty");
      await expect(empty).toBeVisible();
      const emptyLink = empty.getByRole("link");
      await expect(emptyLink).toBeVisible();
      await expect(emptyLink).toHaveAttribute("href", "/integrations");
    } else {
      await expect(page.getByTestId("invoices-table")).toBeVisible();
      for (const item of items) {
        const row = page.getByTestId(`invoice-row-${item.id}`);
        await expect(row).toBeVisible();
        await expect(row).toContainText(item.customer_name);
        // Layered check: the rendered figure is the API's own number, run
        // through independent formatting — not a hand-typed fixture.
        await expect(page.getByTestId(`amount-${item.id}`)).toHaveText(usd(item.amount_cents));
        await expect(page.getByTestId(`balance-${item.id}`)).toHaveText(usd(item.balance_cents));
        // Blocker/case state land with #16/#19 — the API sends null and the
        // row must show a placeholder, never a fabricated value.
        expect(item.blocker).toBeNull();
        expect(item.case_state).toBeNull();
        await expect(row).toContainText("—");
      }
    }

    await context.close();
  });

  test("clicking a row opens the detail screen with a matching amount", async ({ browser }) => {
    const context = await authedContext(browser);
    const page = await context.newPage();
    await page.goto("/");
    const token = await clerkToken(page);
    const items = await fetchInvoices(page, token);

    // Guard the row-clicking path: CI's fresh database has zero invoices (no
    // QBO connection ever run), so there is no row to click there. That is a
    // legitimate pass, not a failure — this test only exercises the click
    // once a tenant actually has synced data.
    test.skip(items.length === 0, "no invoices synced in this environment");

    const target = items[0];
    await page.goto("/invoices");
    await page.getByTestId(`invoice-row-${target.id}`).click();
    await page.waitForURL(new RegExp(`/invoices/${target.id}$`));

    const detail = await fetchInvoice(page, token, target.id);

    await expect(page.getByRole("heading", { name: `Invoice ${detail.number}` })).toBeVisible();
    await expect(page.getByTestId("detail-amount")).toHaveText(usd(detail.amount_cents));
    await expect(page.getByTestId("detail-balance")).toHaveText(usd(detail.balance_cents));

    expect(detail.timeline.map((event) => event.kind)).toEqual(["created", "synced"]);
    await expect(page.getByTestId("invoice-timeline")).toBeVisible();
    for (let i = 0; i < detail.timeline.length; i++) {
      await expect(page.getByTestId(`timeline-event-${i}`)).toContainText(detail.timeline[i].summary);
    }

    await context.close();
  });
});
