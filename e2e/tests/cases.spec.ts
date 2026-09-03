import { expect, test, type Page } from "@playwright/test";
import { API_URL } from "../helpers/env";
import { authedContext } from "../helpers/session";

type EvidenceRef = { entity: string; id: string; field: string; note: string };
type CaseItem = {
  id: string;
  state: string;
  blocker_type: string | null;
  blocker_confidence: number | null;
  evidence: EvidenceRef[];
  days_overdue: number;
  invoice: { id: string; number: string; balance_cents: number };
  customer: { id: string; name: string };
};
type CasesResponse = { items: CaseItem[]; counts: Record<string, number> };
type CaseDetail = CaseItem & { draft: { draft_body: string } | null };

// Independent of frontend/lib/money.ts on purpose (layered check).
function usd(cents: number): string {
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(cents / 100);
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

test.describe("cases", () => {
  test("queue lists every case with its blocker, matching GET /cases", async ({ browser }) => {
    const context = await authedContext(browser);
    const page = await context.newPage();
    await page.goto("/");
    const token = await clerkToken(page);
    const { items, counts } = await api<CasesResponse>(page, token, "/cases");

    await page.goto("/cases");
    await expect(page.getByRole("heading", { name: "Cases" })).toBeVisible();

    if (items.length === 0) {
      // Fresh CI database: no synced invoices, so the opener has nothing to open.
      await expect(page.getByTestId("cases-empty")).toBeVisible();
    } else {
      await expect(page.getByTestId("cases-table")).toBeVisible();
      for (const item of items) {
        const row = page.getByTestId(`case-row-${item.id}`);
        await expect(row).toContainText(item.customer.name);
        await expect(row).toContainText(item.invoice.number);
        await expect(page.getByTestId(`balance-${item.id}`)).toHaveText(usd(item.invoice.balance_cents));
        await expect(page.getByTestId(`state-${item.id}`)).toHaveText(item.state);
        // Blocker is the API's label + a plain-text confidence, or a placeholder.
        const blocker = page.getByTestId(`blocker-${item.id}`);
        if (item.blocker_type) {
          await expect(blocker).toContainText(item.blocker_type);
          await expect(blocker).toContainText((item.blocker_confidence ?? 0).toFixed(2));
        } else {
          await expect(blocker).toHaveText("—");
        }
      }
      for (const [state, count] of Object.entries(counts)) {
        await expect(page.getByTestId(`state-filter-${state}`)).toContainText(String(count));
      }
      // Filtering by a state shows only that state's rows.
      const [state, count] = Object.entries(counts)[0];
      await page.getByTestId(`state-filter-${state}`).click();
      await page.waitForURL(new RegExp(`/cases\\?state=${state}$`));
      await expect(page.getByTestId("cases-table").locator("[data-testid^=case-row-]")).toHaveCount(count);
    }

    await context.close();
  });

  test("detail shows the case state and evidence links that navigate", async ({ browser }) => {
    const context = await authedContext(browser);
    const page = await context.newPage();
    await page.goto("/");
    const token = await clerkToken(page);
    const { items } = await api<CasesResponse>(page, token, "/cases");
    test.skip(items.length === 0, "no cases in this environment");

    // Prefer a diagnosed case so the evidence list is exercised.
    const target = items.find((c) => c.evidence.length > 0) ?? items[0];
    await page.goto("/cases");
    await page.getByTestId(`case-row-${target.id}`).click();
    await page.waitForURL(new RegExp(`/cases/${target.id}$`));

    const detail = await api<CaseDetail>(page, token, `/cases/${target.id}`);
    await expect(page.getByRole("heading", { name: `Case ${detail.invoice.number}` })).toBeVisible();
    // Layered: the state on screen is the API's state, not a stale render.
    await expect(page.getByTestId("detail-state")).toHaveText(detail.state);
    await expect(page.getByTestId("detail-balance")).toHaveText(usd(detail.invoice.balance_cents));

    if (detail.blocker_type) {
      await expect(page.getByTestId("detail-blocker")).toContainText(detail.blocker_type);
      await expect(page.getByTestId("detail-confidence")).toHaveText(
        (detail.blocker_confidence ?? 0).toFixed(2),
      );
    }
    if (detail.draft) {
      await expect(page.getByTestId("detail-draft")).toContainText(detail.draft.draft_body.slice(0, 40));
    }

    test.skip(detail.evidence.length === 0, "case has no evidence yet");
    for (let i = 0; i < detail.evidence.length; i++) {
      const ref = page.getByTestId(`evidence-${i}`);
      await expect(ref).toContainText(detail.evidence[i].note);
    }
    // Click the first evidence link and assert it lands on a real entity page.
    const first = detail.evidence.findIndex((e) => e.entity === "invoice" || e.entity === "customer");
    test.skip(first < 0, "no navigable evidence entity on this case");
    const link = page.getByTestId(`evidence-${first}`).getByRole("link");
    const href = await link.getAttribute("href");
    expect(href).toMatch(/^\/invoices\/[0-9a-f-]{36}$/);
    await link.click();
    await page.waitForURL(new RegExp(`${href}$`));
    await expect(page.getByRole("heading", { name: /^Invoice / })).toBeVisible();

    await context.close();
  });
});
