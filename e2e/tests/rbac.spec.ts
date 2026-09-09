import { type Page } from "@playwright/test";
import { expect, test } from "../helpers/test";
import { apiRequest, signedIn, type Signed } from "../helpers/api";
import { API_URL } from "../helpers/env";
import { sql } from "../helpers/db";
import { Seed } from "../helpers/seed";
import { ROLES, type Role } from "../helpers/session";

/**
 * Who may do what (planning pack §12): the role matrix through the real API
 * as each seeded user, the anonymous case, and tenant isolation — a second
 * tenant's rows are invisible to this one on every route (404, never 403).
 */

type Row = { path: string; method: "GET" | "POST"; body?: unknown; allowed: Record<Role, boolean>; okStatus?: number[] };

const sessions: Partial<Record<Role, Signed>> = {};
let seed: Seed;
let caseForDispute: string;
let caseForFlag: string;

test.describe("rbac and tenant isolation", () => {
  test.beforeAll(async ({ browser }) => {
    for (const role of ROLES) sessions[role] = await signedIn(browser, role);
    seed = new Seed(sessions.staff!.tenantId);
    const customer = seed.customer();
    caseForDispute = seed.case(seed.invoice(customer.id, { amountCents: 100, dueDaysAgo: 10 }).id, { state: "DISPUTED" });
    seed.dispute(caseForDispute, "claim");
    caseForFlag = seed.case(seed.invoice(customer.id, { amountCents: 100, dueDaysAgo: 10 }).id, { state: "CONTACTED" });
  });
  test.afterAll(async () => {
    seed.cleanup();
    for (const s of Object.values(sessions)) await s?.context.close();
  });

  test("the role matrix: staff works cases; manager also audits, syncs and resolves; admin connects sources", async () => {
    const matrix: Row[] = [
      { path: "/me", method: "GET", allowed: { staff: true, manager: true, admin: true } },
      { path: "/dashboard", method: "GET", allowed: { staff: true, manager: true, admin: true } },
      { path: "/analytics", method: "GET", allowed: { staff: true, manager: true, admin: true } },
      { path: "/cases", method: "GET", allowed: { staff: true, manager: true, admin: true } },
      { path: "/invoices", method: "GET", allowed: { staff: true, manager: true, admin: true } },
      { path: "/payments/unmatched", method: "GET", allowed: { staff: true, manager: true, admin: true } },
      { path: "/disputes", method: "GET", allowed: { staff: true, manager: true, admin: true } },
      { path: "/integrations", method: "GET", allowed: { staff: true, manager: true, admin: true } },
      { path: "/audit?limit=1", method: "GET", allowed: { staff: false, manager: true, admin: true } },
      // Manager-only writes. A resolve on a case with no open dispute is a 404, which still proves the gate.
      { path: `/cases/${caseForDispute}/resolve-dispute`, method: "POST", body: { resolution: "x", outcome_amount_cents: 0 }, allowed: { staff: false, manager: true, admin: true }, okStatus: [200, 404, 409] },
      // Admin-only: starting an OAuth dance for a data source.
      { path: "/integrations/qbo/connect", method: "POST", allowed: { staff: false, manager: false, admin: true } },
      { path: "/integrations/gmail/connect", method: "POST", allowed: { staff: false, manager: false, admin: true } },
      // Manager+: mailbox via Nylas (the connect step only mints a URL; nothing is created).
      { path: "/integrations/nylas/connect", method: "POST", body: { provider: "google" }, allowed: { staff: false, manager: true, admin: true }, okStatus: [200, 503] },
    ];
    for (const row of matrix) {
      for (const role of ROLES) {
        const res = await apiRequest(sessions[role]!.page, row.method, row.path, row.body);
        const ok = row.okStatus ?? [200, 202];
        if (row.allowed[role]) {
          expect(ok, `${role} ${row.method} ${row.path} → ${res.status()} ${await res.text()}`).toContain(res.status());
        } else {
          expect(res.status(), `${role} ${row.method} ${row.path} must be forbidden`).toBe(403);
        }
      }
    }
    // Staff CAN flag a dispute (that is their job); the case moves.
    const flagged = await apiRequest(sessions.staff!.page, "POST", `/cases/${caseForFlag}/flag-dispute`, { reason: "staff flag" });
    expect(flagged.status()).toBe(200);
  });

  test("anonymous and forged requests are refused with 401 on every authenticated route", async ({ request }) => {
    for (const path of ["/me", "/dashboard", "/cases", "/invoices", "/audit", "/payments/unmatched", "/integrations", "/analytics"]) {
      expect((await request.get(`${API_URL}${path}`)).status(), path).toBe(401);
      const forged = await request.get(`${API_URL}${path}`, { headers: { Authorization: "Bearer not.a.jwt" } });
      expect(forged.status(), `${path} with a forged token`).toBe(401);
    }
    // The Clerk webhook is signature-gated, not session-gated.
    const unsigned = await request.post(`${API_URL}/webhooks/clerk`, { data: { type: "user.created" } });
    expect([400, 401, 403]).toContain(unsigned.status());
    // Health is public and truthful.
    expect(await (await request.get(`${API_URL}/healthz`)).json()).toEqual({ ok: true, db: "up" });
  });

  test("another tenant's rows do not exist for this one: 404 on every by-id route and absent from every list", async () => {
    const { page } = sessions.staff!;
    const foreignTenant = sql(`insert into tenants (clerk_org_id, name) values ('${seed.stamp}-org', '${seed.stamp} Foreign Tenant') returning id`);
    const foreign = new Seed(foreignTenant);
    try {
      const customer = foreign.customer({ name: `${foreign.stamp} Foreign Co` });
      const invoice = foreign.invoice(customer.id, { amountCents: 55_555, dueDaysAgo: 40 });
      const caseId = foreign.case(invoice.id, { state: "DISPUTED" });
      const disputeId = foreign.dispute(caseId, "foreign claim");
      const payment = foreign.payment({ customerId: customer.id, amountCents: 55_555, receivedDate: "2026-01-01" });
      foreign.communication(caseId, { direction: "outbound", draftBody: "foreign draft" });

      const byId = [
        `/cases/${caseId}`,
        `/invoices/${invoice.id}`,
        `/disputes/${disputeId}`,
        `/communications?case_id=${caseId}`,
        `/agent-runs?case_id=${caseId}`,
      ];
      for (const path of byId) {
        const res = await apiRequest(page, "GET", path);
        expect(res.status(), path).toBe([`/agent-runs?case_id=${caseId}`].includes(path) ? 200 : 404);
      }
      expect((await (await apiRequest(page, "GET", `/agent-runs?case_id=${caseId}`)).json()).items).toEqual([]);
      for (const [method, path, body] of [
        ["POST", `/cases/${caseId}/approve-send`, {}],
        ["POST", `/cases/${caseId}/reject-draft`, { reason: "x" }],
        ["POST", `/cases/${caseId}/flag-dispute`, { reason: "x" }],
        ["POST", `/payments/${payment}/match`, { invoice_id: invoice.id }],
      ] as const) {
        expect((await apiRequest(page, method, path, body)).status(), path).toBe(404);
      }
      expect((await apiRequest(sessions.manager!.page, "POST", `/cases/${caseId}/resolve-dispute`, { resolution: "x", outcome_amount_cents: 0 })).status()).toBe(404);

      const lists = await Promise.all([
        listIds(page, "/cases?limit=500"),
        listIds(page, "/invoices?limit=100"),
        listIds(page, "/disputes"),
        listIds(page, "/payments/unmatched"),
      ]);
      expect(lists[0]).not.toContain(caseId);
      expect(lists[1]).not.toContain(invoice.id);
      expect(lists[2]).not.toContain(disputeId);
      expect(lists[3]).not.toContain(payment);
      const audit = await apiRequest(sessions.manager!.page, "GET", `/audit?entity_id=${caseId}`);
      expect((await audit.json()).items).toEqual([]);

      await page.goto(`/cases/${caseId}`);
      await expect(page.getByText(/could not be found/i)).toBeVisible();
      await page.goto(`/communications?case_id=${caseId}`);
      await expect(page.getByTestId("communications-error")).toHaveText("Case not found.");
      await page.goto("/payments");
      await expect(page.getByTestId(`payment-row-${payment}`)).toHaveCount(0);
    } finally {
      foreign.cleanup();
      // The worker schedules recurring jobs for every tenant it sees, including this one.
      sql(`delete from jobs where tenant_id = '${foreignTenant}';
           alter table audit_log disable trigger audit_log_append_only;
           delete from audit_log where tenant_id = '${foreignTenant}';
           alter table audit_log enable trigger audit_log_append_only;
           delete from roles where tenant_id = '${foreignTenant}';
           delete from tenants where id = '${foreignTenant}'`);
    }
  });
});

async function listIds(page: Page, path: string): Promise<string[]> {
  const res = await apiRequest(page, "GET", path);
  expect(res.ok(), path).toBe(true);
  const body = (await res.json()) as { items: Array<{ id: string }> };
  return body.items.map((i) => i.id);
}
