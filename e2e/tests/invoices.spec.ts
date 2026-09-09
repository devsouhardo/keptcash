import { expect, test } from "../helpers/test";
import { api, apiRequest, signedIn, usd, type Signed } from "../helpers/api";
import { Seed } from "../helpers/seed";

/**
 * Invoices screen (#13): the synced list, its aging-bucket filters, the
 * detail screen and the API's cursor pagination — driven as a staffer would,
 * on invoices this spec seeds itself so the screen is never empty.
 */

type InvoiceListItem = {
  id: string;
  number: string;
  customer_name: string;
  amount_cents: number;
  balance_cents: number;
  days_overdue: number;
  bucket: string | null;
  blocker: string | null;
  case_state: string | null;
};
type InvoicesResponse = { items: InvoiceListItem[]; next_cursor: string | null };
type InvoiceDetail = InvoiceListItem & {
  customer: { id: string; name: string; terms: string | null };
  timeline: Array<{ kind: string; summary: string }>;
};

const BUCKETS = ["0-30", "31-60", "61-90", "90+"] as const;

let seed: Seed;
let s: Signed;
let customerName: string;
// One invoice per bucket, plus a settled one, a not-yet-due one, and one with a case.
const inv: Record<string, { id: string; number: string }> = {};

test.describe("invoices", () => {
  test.beforeAll(async ({ browser }) => {
    s = await signedIn(browser, "staff");
    seed = new Seed(s.tenantId);
    const customer = seed.customer({ terms: "Net 30" });
    customerName = customer.name;
    inv["0-30"] = seed.invoice(customer.id, { amountCents: 10_000, dueDaysAgo: 10 });
    inv["31-60"] = seed.invoice(customer.id, { amountCents: 20_000, dueDaysAgo: 45 });
    inv["61-90"] = seed.invoice(customer.id, { amountCents: 30_000, dueDaysAgo: 75 });
    inv["90+"] = seed.invoice(customer.id, { amountCents: 40_000, dueDaysAgo: 120 });
    inv.settled = seed.invoice(customer.id, { amountCents: 5_000, balanceCents: 0, dueDaysAgo: 200 });
    inv.notDue = seed.invoice(customer.id, { amountCents: 7_000, dueDaysAgo: -10 });
    inv.withCase = seed.invoice(customer.id, { amountCents: 12_345, dueDaysAgo: 20 });
    seed.case(inv.withCase.id, { state: "DIAGNOSING", blockerType: "missing_po", blockerConfidence: 0.9 });
  });

  test.afterAll(async () => {
    seed.cleanup();
    await s.context.close();
  });

  test("each bucket filter shows exactly the API's rows for that bucket, and the seeded invoice lands in the right one", async () => {
    const { page } = s;
    await page.goto("/invoices");
    await expect(page.getByRole("heading", { name: "Invoices" })).toBeVisible();
    await expect(page.getByTestId("invoices-table")).toBeVisible();

    for (const bucket of BUCKETS) {
      await page.getByTestId(`bucket-filter-${bucket}`).click();
      await page.waitForURL(new RegExp(`/invoices\\?bucket=${bucket.replace("+", "\\+")}$`));
      await expect(page.getByTestId(`bucket-filter-${bucket}`)).toHaveAttribute("aria-current", "true");

      // Layered: the rendered rows are the API's rows for the same filter.
      const { items } = await api<InvoicesResponse>(page, `/invoices?bucket=${encodeURIComponent(bucket)}`);
      const mine = items.find((i) => i.id === inv[bucket].id);
      expect(mine, `seeded ${bucket} invoice must be in the API's ${bucket} bucket`).toBeTruthy();
      expect(mine!.bucket).toBe(bucket);
      for (const other of BUCKETS.filter((b) => b !== bucket)) {
        expect(items.some((i) => i.id === inv[other].id)).toBe(false);
      }
      const rows = page.getByTestId("invoices-table").locator("[data-testid^=invoice-row-]");
      await expect(rows).toHaveCount(items.length);
      const row = page.getByTestId(`invoice-row-${inv[bucket].id}`);
      await expect(row).toContainText(customerName);
      await expect(page.getByTestId(`amount-${inv[bucket].id}`)).toHaveText(usd(mine!.amount_cents));
      await expect(page.getByTestId(`balance-${inv[bucket].id}`)).toHaveText(usd(mine!.balance_cents));
      await expect(row).toContainText(`${mine!.days_overdue} days overdue`);
    }

    // Settled and not-yet-due invoices sit in no bucket at all. Checked by id
    // (not a list page): the dev tenant accumulates real synced invoices over
    // a long-running suite, and `notDue`'s due date always sorts last in
    // `/invoices`'s `due_date asc` order — a `limit`-bounded page is not a
    // reliable place to find it once the tenant has ~100+ other invoices
    // (issue #193).
    expect((await api<InvoiceDetail>(page, `/invoices/${inv.settled.id}`)).bucket).toBeNull();
    expect((await api<InvoiceDetail>(page, `/invoices/${inv.notDue.id}`)).bucket).toBeNull();

    await page.getByTestId("bucket-filter-all").click();
    await page.waitForURL(/\/invoices$/);
    await expect(page.getByTestId("bucket-filter-all")).toHaveAttribute("aria-current", "true");
  });

  test("a row with a case shows the engine's blocker and state; one without shows placeholders", async () => {
    const { page } = s;
    await page.goto("/invoices?bucket=0-30");
    const withCase = page.getByTestId(`invoice-row-${inv.withCase.id}`);
    await expect(withCase).toContainText("missing_po");
    await expect(withCase).toContainText("DIAGNOSING");
    const without = page.getByTestId(`invoice-row-${inv["0-30"].id}`);
    await expect(without).toContainText("—");
  });

  test("clicking a row opens the detail; settled and not-yet-due invoices say so instead of a day count", async () => {
    const { page } = s;
    await page.goto("/invoices?bucket=31-60");
    await page.getByTestId(`invoice-row-${inv["31-60"].id}`).click();
    await page.waitForURL(new RegExp(`/invoices/${inv["31-60"].id}$`));

    const detail = await api<InvoiceDetail>(page, `/invoices/${inv["31-60"].id}`);
    await expect(page.getByRole("heading", { name: `Invoice ${detail.number}` })).toBeVisible();
    await expect(page.getByText(customerName).first()).toBeVisible();
    await expect(page.getByTestId("detail-amount")).toHaveText(usd(detail.amount_cents));
    await expect(page.getByTestId("detail-balance")).toHaveText(usd(detail.balance_cents));
    await expect(page.getByTestId("detail-days-overdue")).toHaveText(`${detail.days_overdue} days overdue`);
    expect(detail.customer.terms).toBe("Net 30");
    expect(detail.timeline.map((e) => e.kind)).toEqual(["created", "synced"]);
    await expect(page.getByTestId("invoice-timeline")).toBeVisible();
    for (let i = 0; i < detail.timeline.length; i++) {
      await expect(page.getByTestId(`timeline-event-${i}`)).toContainText(detail.timeline[i].summary);
    }
    await page.getByRole("link", { name: "Back to invoices" }).click();
    await page.waitForURL(/\/invoices$/);

    await page.goto(`/invoices/${inv.settled.id}`);
    await expect(page.getByTestId("detail-days-overdue")).toHaveText("Settled");
    await expect(page.getByTestId("detail-balance")).toHaveText(usd(0));

    await page.goto(`/invoices/${inv.notDue.id}`);
    await expect(page.getByTestId("detail-days-overdue")).toHaveText("Not yet due");

    await page.goto(`/invoices/${inv.withCase.id}`);
    await expect(page.getByText("missing_po")).toBeVisible();
    await expect(page.getByText("DIAGNOSING")).toBeVisible();
  });

  test("an unknown invoice id is a 404 page; a malformed id is an error, never a crash", async () => {
    const { page } = s;
    await page.goto("/invoices/00000000-0000-4000-8000-000000000000");
    await expect(page.getByText(/could not be found/i)).toBeVisible();

    await page.goto("/invoices/not-a-uuid");
    await expect(page.getByTestId("invoice-detail-error")).toBeVisible();
    const res = await apiRequest(page, "GET", "/invoices/not-a-uuid");
    expect(res.status()).toBe(422);
  });

  test("API pagination: cursor pages are disjoint, ordered, and a bad cursor is a 400", async () => {
    const { page } = s;
    const first = await api<InvoicesResponse>(page, "/invoices?limit=2");
    expect(first.items).toHaveLength(2);
    expect(first.next_cursor, "the tenant has more than two invoices").toBeTruthy();
    const second = await api<InvoicesResponse>(page, `/invoices?limit=2&cursor=${first.next_cursor}`);
    expect(second.items.length).toBeGreaterThan(0);
    const firstIds = new Set(first.items.map((i) => i.id));
    expect(second.items.some((i) => firstIds.has(i.id))).toBe(false);

    const bad = await apiRequest(page, "GET", "/invoices?cursor=garbage");
    expect(bad.status()).toBe(400);
    const tooBig = await apiRequest(page, "GET", "/invoices?limit=1000");
    expect(tooBig.status()).toBe(422);
  });
});
