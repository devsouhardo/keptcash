import { expect, test } from "../helpers/test";
import { api, apiRequest, signedIn, type Signed } from "../helpers/api";
import { sql } from "../helpers/db";
import { Seed } from "../helpers/seed";

/**
 * Audit log screen (manager+) and the case's "Agent activity" tab (#65).
 *
 * Seeds one diagnosis run with its step trace and one audit entry (no live
 * LLM needed). Rows carry a sentinel that must never reach the screen: the
 * whitelist is proven by its absence.
 */
const SENTINEL = "NEVER-SHOWN-RATIONALE";

const RUN_FIELDS = [
  "id",
  "model",
  "prompt_version",
  "action",
  "confidence",
  "tokens_in",
  "tokens_out",
  "cost_estimate_cents",
  "human_intervened",
  "started_at",
  "finished_at",
  "actions",
].sort();

type AuditItem = { id: number; action: string; entity_type: string; entity_id: string };
type AuditResponse = { items: AuditItem[]; next_cursor: string | null };
type AgentRunsResponse = { items: Array<Record<string, unknown> & { actions: Record<string, unknown>[] }> };

let manager: Signed;
let seed: Seed;
const s = { caseId: "", runId: "", action: "" };

test.describe("audit log + agent activity", () => {
  test.beforeAll(async ({ browser }) => {
    manager = await signedIn(browser, "manager");
    seed = new Seed(manager.tenantId);
    const customer = seed.customer();
    const invoice = seed.invoice(customer.id, { amountCents: 12_345, dueDaysAgo: 10 });
    s.caseId = seed.case(invoice.id);
    s.action = `${seed.stamp}_diagnosed`;
    s.runId = sql(
      `insert into agent_runs (tenant_id, case_id, trigger, model, prompt_version, tokens_in,
                               tokens_out, cost_estimate_cents, action, confidence,
                               external_result, finished_at)
       values ('${manager.tenantId}', '${s.caseId}', 'schedule', 'gemini-2.5-flash', '${seed.stamp}',
               1200, 80, 3, 'diagnose', 0.87, '{"rationale": "${SENTINEL}"}', now())
       returning id`,
    );
    sql(
      `insert into agent_actions (tenant_id, agent_run_id, seq, tool, input, output_summary)
       values ('${manager.tenantId}', '${s.runId}', 1, 'get_invoice', '{"prompt": "${SENTINEL}"}', '{"number": "${invoice.number}"}'),
              ('${manager.tenantId}', '${s.runId}', 2, 'get_customer', '{"prompt": "${SENTINEL}"}', '{"name": "${customer.name}"}')`,
    );
    sql(
      `insert into audit_log (tenant_id, actor_type, actor_id, action, entity_type, entity_id, before, after, agent_run_id)
       values ('${manager.tenantId}', 'agent', null, '${s.action}', 'collection_case', '${s.caseId}',
               '{"blocker_type": null}', '{"blocker_type": "missing_po"}', '${s.runId}')`,
    );
  });

  test.afterAll(async () => {
    seed.cleanup();
    await manager.context.close();
  });

  test("manager sees audit rows; the entity filter narrows them to the API's rows; before/after toggles; Clear resets", async () => {
    const { page } = manager;
    await page.goto("/audit");
    await expect(page.getByRole("heading", { name: "Audit" })).toBeVisible();
    await expect(page.getByTestId("audit-table")).toBeVisible();

    await page.getByLabel("Entity type").fill("collection_case");
    await page.getByLabel("Entity id").fill(s.caseId);
    await page.getByRole("button", { name: "Filter" }).click();
    await page.waitForURL(/\/audit\?.*entity_id=/);

    const { items } = await api<AuditResponse>(page, `/audit?entity_type=collection_case&entity_id=${s.caseId}`);
    expect(items.map((i) => i.action)).toEqual([s.action]);
    const rows = page.getByTestId("audit-table").locator("[data-testid^=audit-row-]");
    await expect(rows).toHaveCount(items.length);
    const row = page.getByTestId(`audit-row-${items[0].id}`);
    await expect(row).toContainText("agent");
    await expect(row).toContainText("collection_case");

    await expect(row.getByTestId("audit-after")).toBeHidden();
    await row.getByText("before / after").click();
    await expect(row.getByTestId("audit-before")).toContainText('"blocker_type": null');
    await expect(row.getByTestId("audit-after")).toContainText('"blocker_type": "missing_po"');

    await page.getByRole("link", { name: "Clear" }).click();
    await page.waitForURL(/\/audit$/);
    await expect(page.getByLabel("Entity id")).toHaveValue("");
  });

  test("a filter that matches nothing says so; older entries page through the cursor; a bad cursor is a 400", async () => {
    const { page } = manager;
    await page.goto("/audit?entity_type=no_such_entity");
    await expect(page.getByTestId("audit-empty")).toHaveText("No audit entries match.");

    const first = await api<AuditResponse>(page, "/audit");
    test.skip(first.next_cursor === null, "fewer than one page of audit entries in this tenant");
    await page.goto("/audit");
    await page.getByTestId("audit-next").click();
    await page.waitForURL(/\/audit\?cursor=/);
    const second = await api<AuditResponse>(page, `/audit?cursor=${first.next_cursor}`);
    expect(second.items.length).toBeGreaterThan(0);
    expect(second.items[0].id).toBeLessThan(first.items[first.items.length - 1].id);
    await expect(page.getByTestId(`audit-row-${second.items[0].id}`)).toBeVisible();
    await expect(page.getByTestId(`audit-row-${first.items[0].id}`)).toHaveCount(0);
    expect((await apiRequest(page, "GET", "/audit?cursor=garbage")).status()).toBe(400);
  });

  test("staff gets the API's denial rendered plainly; admin sees the log", async ({ browser }) => {
    const staff = await signedIn(browser, "staff");
    await staff.page.goto("/audit");
    const res = await apiRequest(staff.page, "GET", "/audit");
    expect(res.status()).toBe(403);
    const { detail } = (await res.json()) as { detail: string };
    await expect(staff.page.getByTestId("audit-denied")).toContainText(detail);
    await expect(staff.page.getByTestId("audit-table")).toHaveCount(0);
    await staff.context.close();

    const admin = await signedIn(browser, "admin");
    await admin.page.goto(`/audit?entity_type=collection_case&entity_id=${s.caseId}`);
    await expect(admin.page.getByTestId("audit-table")).toContainText(s.action);
    await admin.context.close();
  });

  test("agent activity tab lists the diagnosis run with model + confidence and nothing more", async () => {
    const { page } = manager;
    await page.goto(`/cases/${s.caseId}`);
    await page.getByRole("link", { name: "Agent activity" }).click();
    await page.waitForURL(/tab=agent/);

    const { items } = await api<AgentRunsResponse>(page, `/agent-runs?case_id=${s.caseId}`);
    expect(items.map((r) => r.id)).toEqual([s.runId]);
    expect(Object.keys(items[0]).sort()).toEqual(RUN_FIELDS);

    const run = page.getByTestId(`agent-run-${s.runId}`);
    await expect(run).toContainText("gemini-2.5-flash");
    await expect(run).toContainText("diagnose");
    await expect(run).toContainText("0.87");
    await expect(run).toContainText(seed.stamp); // prompt_version

    await run.getByRole("group").locator("summary").click();
    const steps = run.locator("[data-testid^=agent-step-]");
    await expect(steps).toHaveCount(2);
    await expect(steps.nth(0)).toContainText("get_invoice");
    await expect(steps.nth(1)).toContainText("get_customer");

    // Whitelist: rationale, prompt bodies and tool inputs never reach the screen.
    await expect(page.locator("body")).not.toContainText(SENTINEL);

    const auditLink = page.getByRole("link", { name: "Audit entries" });
    await expect(auditLink).toHaveAttribute("href", `/audit?entity_type=collection_case&entity_id=${s.caseId}`);
    await auditLink.click();
    await expect(page.getByTestId("audit-table")).toContainText(s.action);
  });
});
