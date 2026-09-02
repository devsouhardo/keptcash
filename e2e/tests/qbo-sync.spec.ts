import { expect, test } from "@playwright/test";
import { API_URL, requireQboSandbox } from "../helpers/env";
import { authedContext } from "../helpers/session";

/**
 * Drives the REAL connected QuickBooks sandbox: triggers a sync through the
 * API as a signed-in admin and polls until rows land. Skips loudly (never
 * silently passes) when sandbox credentials are absent.
 *
 * Needs a QBO connection already established for the dev tenant — the OAuth
 * consent step is human-only. Without it the trigger returns 409 and this
 * spec skips rather than failing, since an unconnected sandbox is an
 * environment gap, not a regression.
 */
test.describe("QBO sync against the real sandbox", () => {
  test.beforeAll(() => {
    try {
      requireQboSandbox();
    } catch (error) {
      test.skip(true, `SKIPPED — ${(error as Error).message}`);
    }
  });

  test("a manual trigger syncs invoices and payments", async ({ browser }) => {
    const context = await authedContext(browser, "admin");
    const page = await context.newPage();
    await page.goto("/");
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
    const auth = { Authorization: `Bearer ${token}` };

    const triggered = await page.request.post(`${API_URL}/integrations/qbo/sync`, {
      headers: auth,
    });
    if (triggered.status() === 409) {
      test.skip(true, "SKIPPED — QuickBooks is not connected for the dev tenant");
    }
    expect(triggered.status(), await triggered.text()).toBe(202);

    // Poll the integrations list until the worker reports a successful run.
    await expect
      .poll(
        async () => {
          const res = await page.request.get(`${API_URL}/integrations`, { headers: auth });
          if (!res.ok()) return null;
          const body = (await res.json()) as {
            items: Array<{
              provider: string;
              sync_health?: { counts?: Record<string, number>; last_error?: string | null };
            }>;
          };
          return body.items.find((r) => r.provider === "qbo")?.sync_health ?? null;
        },
        { timeout: 120_000, intervals: [2_000], message: "waiting for a qbo_sync run" },
      )
      .toMatchObject({ last_error: null });

    const res = await page.request.get(`${API_URL}/integrations`, { headers: auth });
    const body = (await res.json()) as {
      items: Array<{ provider: string; sync_health?: { counts?: Record<string, number> } }>;
    };
    const counts = body.items.find((r) => r.provider === "qbo")?.sync_health?.counts ?? {};

    expect(counts.invoices, "sandbox should have invoices").toBeGreaterThan(0);
    expect(counts.payments, "sandbox should have payments").toBeGreaterThan(0);

    await context.close();
  });
});
