import { execFileSync } from "node:child_process";
import { expect, test, type Page } from "@playwright/test";
import { API_URL } from "../helpers/env";
import { authedContext } from "../helpers/session";

/**
 * Analytics screen (#64): the numbers on screen are the numbers `GET /analytics`
 * returns, checked layered (rendered text vs the API body, formatted here with
 * formatters independent of frontend/lib).
 *
 * Seeds straight into Postgres, in the signed-in user's tenant: one CLOSED case
 * with recovered cents inside the 12-week window, plus two sent drafts (one
 * verbatim, one edited) so recovered total and edit rate are both non-trivial.
 */
const DB_URL = process.env.E2E_DATABASE_URL ?? "postgresql://app:app@localhost:5433/keptcash";

type Analytics = {
  recovered_cents: number;
  recovery_rate: number;
  recovered_weekly: Array<{ week_start: string; recovered_cents: number }>;
  dso_trend: Array<{ week_start: string; dso_days: number }>;
  cases_by_state: Record<string, number>;
  edit_rate: number;
  as_of: string;
};

// Independent of frontend/lib on purpose (layered check).
function usd(cents: number): string {
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(cents / 100);
}
function pct(rate: number): string {
  return `${(rate * 100).toFixed(1)}%`;
}

function sql(query: string): string {
  return execFileSync("psql", [DB_URL, "-Atq", "-v", "ON_ERROR_STOP=1", "-c", query], {
    encoding: "utf8",
  }).trim();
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

const stamp = `e2e-${Date.now()}`;
const RECOVERED = 123456;
const seed = { customerId: "", invoiceId: "", caseId: "" };

test.describe("analytics", () => {
  test.beforeAll(async ({ browser }) => {
    const context = await authedContext(browser, "staff");
    const page = await context.newPage();
    await page.goto("/");
    const { tenant_id } = await api<{ tenant_id: string }>(page, await clerkToken(page), "/me");
    await context.close();

    seed.customerId = sql(
      `insert into customers (tenant_id, qbo_id, name, synced_at)
       values ('${tenant_id}', '${stamp}', '${stamp} customer', now()) returning id`,
    );
    seed.invoiceId = sql(
      `insert into invoices (tenant_id, customer_id, qbo_id, number, amount_cents, balance_cents,
                             issued_date, due_date, status, synced_at)
       values ('${tenant_id}', '${seed.customerId}', '${stamp}', '${stamp}', ${RECOVERED}, 0,
               current_date - 60, current_date - 30, 'Paid', now()) returning id`,
    );
    // Seeded directly as CLOSED: there is no user-facing flow that closes a
    // case with a recovered amount without a payment sync.
    seed.caseId = sql(
      `insert into collection_cases (tenant_id, invoice_id, state, recovered_cents, closed_at)
       values ('${tenant_id}', '${seed.invoiceId}', 'CLOSED', ${RECOVERED}, now() - interval '3 days')
       returning id`,
    );
    sql(
      `insert into communications (tenant_id, case_id, direction, draft_body, sent_body)
       values ('${tenant_id}', '${seed.caseId}', 'outbound', '${stamp} verbatim', '${stamp} verbatim'),
              ('${tenant_id}', '${seed.caseId}', 'outbound', '${stamp} draft', '${stamp} edited')`,
    );
  });

  test.afterAll(() => {
    if (!seed.caseId) return;
    sql(
      `delete from communications where case_id = '${seed.caseId}';
       delete from collection_cases where id = '${seed.caseId}';
       delete from invoices where id = '${seed.invoiceId}';
       delete from customers where id = '${seed.customerId}';`,
    );
  });

  test("recovered total, rates, weekly series and cases by state match GET /analytics", async ({
    browser,
  }) => {
    const context = await authedContext(browser, "staff");
    const page = await context.newPage();
    await page.goto("/analytics");
    await expect(page.getByRole("heading", { name: "Analytics" })).toBeVisible();

    const data = await api<Analytics>(page, await clerkToken(page), "/analytics");
    // The seed made these non-trivial; a zero here means the screen proved nothing.
    expect(data.recovered_cents).toBeGreaterThanOrEqual(RECOVERED);
    expect(data.edit_rate).toBeGreaterThan(0);
    expect(data.edit_rate).toBeLessThan(1);
    expect(data.cases_by_state.CLOSED).toBeGreaterThanOrEqual(1);

    await expect(page.getByTestId("recovered-total")).toHaveText(usd(data.recovered_cents));
    await expect(page.getByTestId("recovery-rate")).toHaveText(pct(data.recovery_rate));
    await expect(page.getByTestId("edit-rate")).toHaveText(pct(data.edit_rate));
    await expect(page.getByTestId("edit-rate-meaning")).toContainText("% of drafts sent unedited");

    // Every weekly bucket and every state row carries the API's number, in order.
    for (const point of data.recovered_weekly) {
      await expect(page.getByTestId(`recovered-week-${point.week_start}`)).toHaveText(
        usd(point.recovered_cents),
      );
    }
    for (const point of data.dso_trend) {
      await expect(page.getByTestId(`dso-week-${point.week_start}`)).toHaveText(
        `${point.dso_days.toFixed(1)} days`,
      );
    }
    for (const [state, count] of Object.entries(data.cases_by_state)) {
      await expect(page.getByTestId(`cases-${state}`)).toHaveText(String(count));
    }

    await context.close();
  });
});
