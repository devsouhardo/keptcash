import { expect, test } from "../helpers/test";
import { api, apiRequest, signedIn } from "../helpers/api";
import { requireQboSandbox } from "../helpers/env";

type SyncHealth = {
  counts?: Record<string, number>;
  last_error?: string | null;
  last_run_at?: string | null;
  last_success_at?: string | null;
};
type Integration = { provider: string; sync_health?: SyncHealth };

/**
 * Drives the REAL connected QuickBooks sandbox: triggers a sync through the
 * API as a signed-in admin and waits for that run to finish. Skips loudly
 * (never silently passes) when sandbox credentials are absent.
 *
 * Needs a QBO connection already established for the dev tenant — the OAuth
 * consent step is human-only (`scripts/dev-local.sh connect-sandbox`
 * replays the stored refresh token). Without it the trigger returns 409 and
 * this spec skips rather than failing.
 *
 * The sync is a DELTA on `last_sync_at`: only records QuickBooks reports as
 * changed since the previous run come back, so a re-run against an unchanged
 * sandbox legitimately reports every count as 0. Row counts are required only
 * of a tenant's FIRST sync, the run that proves records flow end to end.
 */
test.describe("QBO sync against the real sandbox", () => {
  test.beforeAll(() => {
    try {
      requireQboSandbox();
    } catch (error) {
      test.skip(true, `SKIPPED — ${(error as Error).message}`);
    }
  });

  test("a manual trigger runs a sync to completion and the screen reports it", async ({ browser }) => {
    const s = await signedIn(browser, "admin");
    const { page } = s;
    const health = async (): Promise<SyncHealth | null> =>
      (await api<{ items: Integration[] }>(page, "/integrations")).items.find((r) => r.provider === "qbo")?.sync_health ?? null;

    // Remember the previous run so this trigger's run can be told apart from it.
    const before = await health();
    const firstEverSync = !before?.last_success_at;

    const triggered = await apiRequest(page, "POST", "/integrations/qbo/sync");
    if (triggered.status() === 409) test.skip(true, "SKIPPED — QuickBooks is not connected for the dev tenant");
    expect(triggered.status(), await triggered.text()).toBe(202);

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
      expect(counts[kind], `sync_health.counts.${kind} must be reported`).toEqual(expect.any(Number));
      expect(counts[kind]).toBeGreaterThanOrEqual(0);
    }
    if (firstEverSync) {
      expect(counts.invoices, "a first sync should import invoices").toBeGreaterThan(0);
      expect(counts.payments, "a first sync should import payments").toBeGreaterThan(0);
    }

    await page.goto("/integrations");
    await expect(page.getByTestId("status-qbo")).toHaveText("Connected");
    await expect(page.getByTestId("sync-error-qbo")).toHaveCount(0);
    for (const value of Object.values(counts)) await expect(page.getByTestId("integration-qbo")).toContainText(String(value));
    await s.context.close();
  });
});
