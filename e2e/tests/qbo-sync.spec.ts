import { expect, test } from "@playwright/test";
import { API_URL, requireQboSandbox } from "../helpers/env";
import { authedContext } from "../helpers/session";

type SyncHealth = {
  counts?: Record<string, number>;
  last_error?: string | null;
  last_run_at?: string | null;
  last_success_at?: string | null;
};

/**
 * Drives the REAL connected QuickBooks sandbox: triggers a sync through the
 * API as a signed-in admin and waits for that run to finish. Skips loudly
 * (never silently passes) when sandbox credentials are absent.
 *
 * Needs a QBO connection already established for the dev tenant — the OAuth
 * consent step is human-only. Without it the trigger returns 409 and this
 * spec skips rather than failing, since an unconnected sandbox is an
 * environment gap, not a regression.
 *
 * The sync is a DELTA on `last_sync_at`: only records QuickBooks reports as
 * changed since the previous run come back. So a successful run against an
 * unchanged sandbox legitimately reports every count as 0, and asserting
 * `counts.invoices > 0` unconditionally would fail on every re-run. Row counts
 * are therefore only required of a tenant's FIRST sync, which is the run that
 * genuinely proves records flow end to end.
 */
test.describe("QBO sync against the real sandbox", () => {
  test.beforeAll(() => {
    try {
      requireQboSandbox();
    } catch (error) {
      test.skip(true, `SKIPPED — ${(error as Error).message}`);
    }
  });

  test("a manual trigger runs a sync to completion", async ({ browser }) => {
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

    const health = async (): Promise<SyncHealth | null> => {
      const res = await page.request.get(`${API_URL}/integrations`, { headers: auth });
      if (!res.ok()) return null;
      const body = (await res.json()) as {
        items: Array<{ provider: string; sync_health?: SyncHealth }>;
      };
      return body.items.find((r) => r.provider === "qbo")?.sync_health ?? null;
    };

    // Remember the previous run so we can tell this trigger's run apart from
    // it. Without this, polling for `last_error: null` is satisfied instantly
    // by the PREVIOUS run's health and proves nothing about this one.
    const before = await health();
    const firstEverSync = !before?.last_success_at;

    const triggered = await page.request.post(`${API_URL}/integrations/qbo/sync`, {
      headers: auth,
    });
    if (triggered.status() === 409) {
      test.skip(true, "SKIPPED — QuickBooks is not connected for the dev tenant");
    }
    expect(triggered.status(), await triggered.text()).toBe(202);

    // Wait for a run that is demonstrably newer than the one above.
    await expect
      .poll(async () => (await health())?.last_run_at ?? null, {
        timeout: 120_000,
        intervals: [2_000],
        message: "waiting for a qbo_sync run newer than the previous one",
      })
      .not.toBe(before?.last_run_at ?? null);

    const after = await health();
    expect(after?.last_error, "the sync must have completed without error").toBeNull();

    const counts = after?.counts ?? {};
    for (const kind of ["customers", "invoices", "payments", "credit_notes"]) {
      expect(counts[kind], `sync_health.counts.${kind} must be reported`).toEqual(
        expect.any(Number),
      );
      expect(counts[kind], `sync_health.counts.${kind} must not be negative`).toBeGreaterThanOrEqual(0);
    }

    if (firstEverSync) {
      // Only a first sync pulls the whole company, so only it can prove rows move.
      expect(counts.invoices, "a first sync should import invoices").toBeGreaterThan(0);
      expect(counts.payments, "a first sync should import payments").toBeGreaterThan(0);
    }

    await context.close();
  });
});
