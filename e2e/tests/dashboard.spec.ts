import { expect, test, type Page } from "@playwright/test";
import { API_URL } from "../helpers/env";
import { authedContext } from "../helpers/session";

type AgingBuckets = {
  "0-30": number;
  "31-60": number;
  "61-90": number;
  "90+": number;
};

type DashboardMetrics = {
  total_ar_cents: number;
  current_cents: number;
  overdue_cents: number;
  aging_buckets: AgingBuckets;
  recovered_cents: number;
  dso_days: number;
  as_of: string;
};

const BUCKET_LABELS: Array<keyof AgingBuckets> = ["0-30", "31-60", "61-90", "90+"];

// Independent of the app's frontend/lib/money.ts on purpose: a layered check
// should catch a bug in that util, not launder it through a shared function.
function usd(cents: number): string {
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(cents / 100);
}

async function fetchDashboard(page: Page): Promise<DashboardMetrics> {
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

  const res = await page.request.get(`${API_URL}/dashboard`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(res.ok(), "GET /dashboard should succeed for a signed-in user").toBe(true);
  return (await res.json()) as DashboardMetrics;
}

test.describe("dashboard", () => {
  test("renders the KPI row and aging buckets from GET /dashboard", async ({ browser }) => {
    const context = await authedContext(browser);
    const page = await context.newPage();
    await page.goto("/");

    const metrics = await fetchDashboard(page);

    await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();

    if (metrics.total_ar_cents === 0) {
      // No synced invoices: the dashboard must point at Integrations, never
      // show zeros pretending to be data.
      const empty = page.getByTestId("dashboard-empty");
      await expect(empty).toBeVisible();
      // Scoped to the empty state: the sidebar also has an "Integrations" link,
      // so an unscoped role query matches two elements and fails strict mode.
      const emptyLink = empty.getByRole("link");
      await expect(emptyLink).toBeVisible();
      await expect(emptyLink).toHaveAttribute("href", "/integrations");
    } else {
      // Layered check: the rendered figure is the API's own number, run
      // through independent formatting — not a hand-typed fixture.
      await expect(page.getByTestId("kpi-total-ar")).toHaveText(usd(metrics.total_ar_cents));
      await expect(page.getByTestId("kpi-current")).toHaveText(usd(metrics.current_cents));
      await expect(page.getByTestId("kpi-overdue")).toHaveText(usd(metrics.overdue_cents));
      await expect(page.getByTestId("kpi-recovered")).toHaveText(usd(metrics.recovered_cents));
      await expect(page.getByTestId("kpi-dso")).toHaveText(`${metrics.dso_days} days`);

      for (const label of BUCKET_LABELS) {
        await expect(page.getByTestId(`aging-bucket-${label}`)).toHaveText(
          usd(metrics.aging_buckets[label]),
        );
      }

      // Fields whose data lands in later issues still render, as placeholders —
      // never omitted, never a fabricated number. Scoped to the populated
      // dashboard: the empty state deliberately replaces the KPI grid rather
      // than showing zeros that look like data.
      for (const label of [
        "Recovery rate",
        "Active cases",
        "Open promises",
        "Drafts awaiting send",
      ]) {
        await expect(page.getByText(label, { exact: true })).toBeVisible();
      }
    }

    await context.close();
  });
});
