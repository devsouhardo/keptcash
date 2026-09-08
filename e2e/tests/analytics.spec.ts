import { expect, test } from "../helpers/test";
import { api, signedIn, usd, type Signed } from "../helpers/api";
import { Seed } from "../helpers/seed";
import { ROLES } from "../helpers/session";

/**
 * Analytics screen (#64): the numbers on screen are the numbers `GET /analytics`
 * returns, and they move by what a seeded closed case adds.
 *
 * Seeds one CLOSED case with recovered cents inside the 12-week window plus two
 * sent drafts (one verbatim, one edited) so recovered total and edit rate are
 * both non-trivial.
 */

type Analytics = {
  recovered_cents: number;
  recovery_rate: number;
  recovered_weekly: Array<{ week_start: string; recovered_cents: number }>;
  dso_trend: Array<{ week_start: string; dso_days: number }>;
  cases_by_state: Record<string, number>;
  edit_rate: number;
  as_of: string;
};

function pct(rate: number): string {
  return `${(rate * 100).toFixed(1)}%`;
}

const RECOVERED = 123_456;
let s: Signed;
let seed: Seed;

test.describe("analytics", () => {
  test.beforeAll(async ({ browser }) => {
    s = await signedIn(browser, "staff");
    seed = new Seed(s.tenantId);
  });
  test.afterAll(async () => {
    seed.cleanup();
    await s.context.close();
  });

  test("recovered total, rates, weekly series and cases by state match GET /analytics and move with seeded data", async () => {
    const { page } = s;
    const before = await api<Analytics>(page, "/analytics");
    const customer = seed.customer();
    const invoice = seed.invoice(customer.id, { amountCents: RECOVERED, balanceCents: 0, dueDaysAgo: 30 });
    // Seeded directly as CLOSED: closing with a recovered amount takes a payment sync (engine-loop.spec.ts).
    const caseId = seed.case(invoice.id, { state: "CLOSED", recoveredCents: RECOVERED, closedDaysAgo: 3 });
    seed.communication(caseId, { direction: "outbound", draftBody: "verbatim", sentBody: "verbatim" });
    seed.communication(caseId, { direction: "outbound", draftBody: "draft", sentBody: "edited" });

    const data = await api<Analytics>(page, "/analytics");
    expect(data.recovered_cents - before.recovered_cents).toBe(RECOVERED);
    expect(data.cases_by_state.CLOSED - (before.cases_by_state.CLOSED ?? 0)).toBe(1);
    expect(data.edit_rate).toBeGreaterThan(0);
    expect(data.edit_rate).toBeLessThan(1);
    expect(data.recovery_rate).toBeGreaterThan(0);
    expect(data.recovery_rate).toBeLessThanOrEqual(1);
    // The closed case lands in exactly one weekly bucket (the week it closed).
    const weekDiffs = data.recovered_weekly.map(
      (w) => w.recovered_cents - (before.recovered_weekly.find((b) => b.week_start === w.week_start)?.recovered_cents ?? 0),
    );
    expect(weekDiffs.filter((d) => d !== 0)).toEqual([RECOVERED]);

    await page.goto("/analytics");
    await expect(page.getByRole("heading", { name: "Analytics" })).toBeVisible();
    await expect(page.getByTestId("recovered-total")).toHaveText(usd(data.recovered_cents));
    await expect(page.getByTestId("recovery-rate")).toHaveText(pct(data.recovery_rate));
    await expect(page.getByTestId("edit-rate")).toHaveText(pct(data.edit_rate));
    await expect(page.getByTestId("edit-rate-meaning")).toContainText("% of drafts sent unedited");
    for (const point of data.recovered_weekly) {
      await expect(page.getByTestId(`recovered-week-${point.week_start}`)).toHaveText(usd(point.recovered_cents));
    }
    for (const point of data.dso_trend) {
      await expect(page.getByTestId(`dso-week-${point.week_start}`)).toHaveText(`${point.dso_days.toFixed(1)} days`);
    }
    for (const [state, count] of Object.entries(data.cases_by_state)) {
      await expect(page.getByTestId(`cases-${state}`)).toHaveText(String(count));
    }
  });

  test("every role can read analytics", async ({ browser }) => {
    for (const role of ROLES) {
      const other = await signedIn(browser, role);
      await other.page.goto("/analytics");
      await expect(other.page.getByTestId("recovered-total")).toBeVisible();
      await expect(other.page.getByTestId("analytics-error")).toHaveCount(0);
      await other.context.close();
    }
  });
});
