import { expect, test } from "../helpers/test";
import { api, signedIn, usd, type Signed } from "../helpers/api";
import { Seed } from "../helpers/seed";

/**
 * Dashboard (#12): the KPI row and aging bars are GET /dashboard's numbers,
 * and those numbers move by exactly what a seeded invoice adds — the product
 * assertion behind the layered one.
 */

type AgingBuckets = { "0-30": number; "31-60": number; "61-90": number; "90+": number };
type DashboardMetrics = {
  total_ar_cents: number;
  current_cents: number;
  overdue_cents: number;
  aging_buckets: AgingBuckets;
  recovered_cents: number;
  dso_days: number;
};
const BUCKET_LABELS: Array<keyof AgingBuckets> = ["0-30", "31-60", "61-90", "90+"];

let s: Signed;
let seed: Seed;

test.describe("dashboard", () => {
  test.beforeAll(async ({ browser }) => {
    s = await signedIn(browser, "admin");
    seed = new Seed(s.tenantId);
  });
  test.afterAll(async () => {
    seed.cleanup();
    await s.context.close();
  });

  test("seeded balances move total AR, current, overdue and each aging bucket by exactly their amount", async () => {
    const { page } = s;
    const before = await api<DashboardMetrics>(page, "/dashboard");

    const customer = seed.customer();
    const add: AgingBuckets = { "0-30": 1_100, "31-60": 2_200, "61-90": 3_300, "90+": 4_400 };
    seed.invoice(customer.id, { amountCents: add["0-30"], dueDaysAgo: 5 });
    seed.invoice(customer.id, { amountCents: add["31-60"], dueDaysAgo: 40 });
    seed.invoice(customer.id, { amountCents: add["61-90"], dueDaysAgo: 70 });
    seed.invoice(customer.id, { amountCents: add["90+"], dueDaysAgo: 100 });
    const current = 5_500;
    seed.invoice(customer.id, { amountCents: current, dueDaysAgo: -15 });
    // Settled money is not AR: this one changes nothing.
    seed.invoice(customer.id, { amountCents: 9_999, balanceCents: 0, dueDaysAgo: 50 });

    const after = await api<DashboardMetrics>(page, "/dashboard");
    const overdue = Object.values(add).reduce((a, b) => a + b, 0);
    expect(after.total_ar_cents - before.total_ar_cents).toBe(overdue + current);
    expect(after.current_cents - before.current_cents).toBe(current);
    expect(after.overdue_cents - before.overdue_cents).toBe(overdue);
    for (const label of BUCKET_LABELS) {
      expect(after.aging_buckets[label] - before.aging_buckets[label]).toBe(add[label]);
    }
    // Invariants the planning pack promises.
    expect(after.current_cents + after.overdue_cents).toBe(after.total_ar_cents);
    expect(BUCKET_LABELS.reduce((sum, l) => sum + after.aging_buckets[l], 0)).toBe(after.overdue_cents);

    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
    await expect(page.getByTestId("kpi-total-ar")).toHaveText(usd(after.total_ar_cents));
    await expect(page.getByTestId("kpi-current")).toHaveText(usd(after.current_cents));
    await expect(page.getByTestId("kpi-overdue")).toHaveText(usd(after.overdue_cents));
    await expect(page.getByTestId("kpi-recovered")).toHaveText(usd(after.recovered_cents));
    await expect(page.getByTestId("kpi-dso")).toHaveText(`${after.dso_days} days`);
    for (const label of BUCKET_LABELS) {
      await expect(page.getByTestId(`aging-bucket-${label}`)).toHaveText(usd(after.aging_buckets[label]));
    }
    // Fields whose data lands with later issues render as placeholders — never
    // omitted, never a fabricated number.
    for (const label of ["Recovery rate", "Active cases", "Open promises", "Drafts awaiting send"]) {
      await expect(page.getByText(label, { exact: true })).toBeVisible();
    }
    await expect(page.getByTestId("api-status")).toContainText("API connected");
    await expect(page.getByTestId("api-status")).toContainText("admin@dev.example.com");
  });

  test("with nothing synced the dashboard points at Integrations instead of showing zeros", async ({ browser }) => {
    // Only reachable on a tenant with no AR at all (fresh CI database). Here
    // the seeded rows above guarantee data, so this proves the populated
    // branch is chosen and documents the contract for the empty one.
    const { page } = s;
    const metrics = await api<DashboardMetrics>(page, "/dashboard");
    await page.goto("/");
    if (metrics.total_ar_cents === 0) {
      const empty = page.getByTestId("dashboard-empty");
      await expect(empty).toBeVisible();
      await expect(empty.getByRole("link")).toHaveAttribute("href", "/integrations");
    } else {
      await expect(page.getByTestId("dashboard-empty")).toHaveCount(0);
      await expect(page.getByTestId("kpi-total-ar")).toBeVisible();
    }
    void browser;
  });
});
