import { expect, test } from "../helpers/test";
import { api, apiRequest, signedIn, usd, type CaseDetail, type Signed } from "../helpers/api";
import { sql } from "../helpers/db";
import { Seed } from "../helpers/seed";

/**
 * v1 surfaces the planning pack promises (§5 screens, §9 API) that are not
 * built yet. Each test is the real spec for that feature, written now and
 * marked `fixme` so it reports as skipped with the reason; delete the fixme
 * line when the feature lands and the assertion becomes the gate.
 */

let s: Signed;
let seed: Seed;

test.describe("planned v1 surfaces (fixme until built)", () => {
  test.beforeAll(async ({ browser }) => {
    s = await signedIn(browser, "staff");
    seed = new Seed(s.tenantId);
  });
  test.afterAll(async () => {
    seed.cleanup();
    await s.context.close();
  });

  test("customer detail: outstanding, overdue, payment history, promises kept/broken, open invoices (§5, GET /customers/{id})", async () => {
    const { page } = s;
    const customer = seed.customer();
    const open = seed.invoice(customer.id, { amountCents: 10_000, dueDaysAgo: 20 });
    seed.invoice(customer.id, { amountCents: 5_000, balanceCents: 0, dueDaysAgo: 60 });
    const caseId = seed.case(open.id, { state: "PROMISE_TO_PAY" });
    const reply = seed.communication(caseId, { direction: "inbound", sentBody: "promise" });
    seed.promise(caseId, { amountCents: 10_000, promisedDate: "2026-12-01", sourceCommunicationId: reply });
    seed.promise(caseId, { amountCents: 10_000, promisedDate: "2026-01-01", sourceCommunicationId: reply, status: "broken" });

    test.fixme(true, "GET /customers/{id} and /customers/[id] are not built yet (planning pack §5 'Customer detail', §9)");
    const res = await apiRequest(page, "GET", `/customers/${customer.id}`);
    expect(res.status()).toBe(200);
    const detail = (await res.json()) as {
      total_outstanding_cents: number;
      overdue_cents: number;
      promises: { kept: number; broken: number };
      open_invoices: Array<{ id: string }>;
    };
    expect(detail.total_outstanding_cents).toBe(10_000);
    expect(detail.overdue_cents).toBe(10_000);
    expect(detail.promises).toEqual({ kept: 0, broken: 1 });
    expect(detail.open_invoices.map((i) => i.id)).toEqual([open.id]);
    await page.goto(`/customers/${customer.id}`);
    await expect(page.getByRole("heading", { name: customer.name })).toBeVisible();
    await expect(page.getByTestId("customer-outstanding")).toHaveText(usd(10_000));
  });

  test("dashboard live KPIs: recovery rate, active cases, open promises, drafts awaiting send (§5 'Dashboard')", async () => {
    const { page } = s;
    const customer = seed.customer();
    const invoice = seed.invoice(customer.id, { amountCents: 1_000, dueDaysAgo: 10 });
    seed.communication(seed.case(invoice.id, { state: "AWAITING_APPROVAL" }), { direction: "outbound", draftBody: "Subject: d\n\nd" });

    const metrics = await api<{ active_cases: number; open_promises: number; drafts_awaiting_send: number; recovery_rate: number }>(page, "/dashboard");
    expect(metrics.drafts_awaiting_send).toBeGreaterThanOrEqual(1);
    await page.goto("/");
    await expect(page.getByTestId("kpi-drafts-awaiting")).toHaveText(String(metrics.drafts_awaiting_send));
    await expect(page.getByTestId("kpi-active-cases")).toHaveText(String(metrics.active_cases));
  });

  test("staff can flag a dispute from the case screen (today: API only, POST /cases/{id}/flag-dispute)", async () => {
    const { page } = s;
    const customer = seed.customer();
    const caseId = seed.case(seed.invoice(customer.id, { amountCents: 1_000, dueDaysAgo: 10 }).id, { state: "CONTACTED" });

    await page.goto(`/cases/${caseId}`);
    await page.getByTestId("flag-dispute-button").click();
    await page.getByTestId("dispute-reason").fill("customer says the amount is wrong");
    await page.getByTestId("flag-dispute-submit").click();
    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${caseId}`)).state).toBe("DISPUTED");
  });

  test("notifications: approval_pending, manager_flag and sync_error reach the user in-app (§8 Notification)", async () => {
    const { page } = s;
    const marker = seed.tag();
    const notificationId = sql(
      `insert into notifications (tenant_id, user_id, kind, payload)
       values ('${s.tenantId}', '${s.userId}', 'sync_error',
               '{"provider":"qbo","message":"${marker}"}'::jsonb)
       returning id`,
    );

    try {
      const res = await apiRequest(page, "GET", "/notifications");
      expect(res.status()).toBe(200);
      const body = (await res.json()) as {
        items: Array<{
          id: string;
          kind: string;
          payload: Record<string, unknown>;
          read_at: string | null;
        }>;
        next_cursor: string | null;
      };
      const seeded = body.items.find((item) => item.id === notificationId);
      expect(seeded).toMatchObject({
        kind: "sync_error",
        payload: { provider: "qbo", message: marker },
        read_at: null,
      });
      const unreadCount = body.items.filter((item) => item.read_at === null).length;

      await page.goto("/");
      const bell = page.getByTestId("notifications-bell");
      await expect(bell).toBeVisible();
      await expect(page.getByTestId("notifications-unread-count")).toHaveText(String(unreadCount));
      await bell.click();

      const panel = page.getByTestId("notifications-panel");
      await expect(panel).toBeVisible();
      await expect(panel).toContainText("sync error");
      await expect(panel).toContainText(marker);

      await panel.getByTestId(`notification-${notificationId}`).getByRole("button", { name: /mark read/i }).click();
      await expect(page.getByTestId("notifications-unread-count")).toHaveText(String(unreadCount - 1));
      await expect(panel.getByTestId(`notification-${notificationId}`)).toHaveAttribute("data-read", "true");
    } finally {
      sql(`delete from notifications where tenant_id = '${s.tenantId}' and id = '${notificationId}'`);
    }
  });
});
