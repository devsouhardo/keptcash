import { execFileSync } from "node:child_process";
import { expect, test, type Page } from "@playwright/test";
import { API_URL } from "../helpers/env";
import { authedContext } from "../helpers/session";

/**
 * Audit log screen (manager+) and the case's "Agent activity" tab (#65).
 *
 * Seeds its own rows straight into Postgres (an `e2e-<timestamp>` case with one
 * diagnosis run, its step trace, and one audit entry) because no user-facing
 * flow creates agent runs without a live LLM. Rows carry a sentinel that must
 * never reach the screen: the whitelist is proven by its absence.
 */
const DB_URL = process.env.E2E_DATABASE_URL ?? "postgresql://app:app@localhost:5433/keptcash";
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
const seed = {
  customerId: "",
  invoiceId: "",
  caseId: "",
  runId: "",
  action: `${stamp}_diagnosed`,
};

test.describe("audit log + agent activity", () => {
  test.beforeAll(async ({ browser }) => {
    // The seeded users' tenant, as the API resolves it — never a hardcoded id.
    const context = await authedContext(browser, "manager");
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
       values ('${tenant_id}', '${seed.customerId}', '${stamp}', '${stamp}', 12345, 12345,
               current_date - 40, current_date - 10, 'Open', now()) returning id`,
    );
    seed.caseId = sql(
      `insert into collection_cases (tenant_id, invoice_id)
       values ('${tenant_id}', '${seed.invoiceId}') returning id`,
    );
    seed.runId = sql(
      `insert into agent_runs (tenant_id, case_id, trigger, model, prompt_version, tokens_in,
                               tokens_out, cost_estimate_cents, action, confidence,
                               external_result, finished_at)
       values ('${tenant_id}', '${seed.caseId}', 'schedule', 'gemini-2.5-flash', '${stamp}',
               1200, 80, 3, 'diagnose', 0.87, '{"rationale": "${SENTINEL}"}', now())
       returning id`,
    );
    sql(
      `insert into agent_actions (tenant_id, agent_run_id, seq, tool, input, output_summary)
       values ('${tenant_id}', '${seed.runId}', 1, 'get_invoice', '{"prompt": "${SENTINEL}"}',
               '{"number": "${stamp}"}'),
              ('${tenant_id}', '${seed.runId}', 2, 'get_customer', '{"prompt": "${SENTINEL}"}',
               '{"name": "${stamp} customer"}')`,
    );
    sql(
      `insert into audit_log (tenant_id, actor_type, actor_id, action, entity_type, entity_id,
                              before, after, agent_run_id)
       values ('${tenant_id}', 'agent', null, '${seed.action}', 'collection_case',
               '${seed.caseId}', '{"blocker_type": null}', '{"blocker_type": "missing_po"}',
               '${seed.runId}')`,
    );
  });

  test.afterAll(() => {
    if (!seed.caseId) return;
    // audit_log is append-only for the app; the test owns its rows and the table.
    sql(
      `alter table audit_log disable trigger audit_log_append_only;
       delete from audit_log where entity_id = '${seed.caseId}';
       alter table audit_log enable trigger audit_log_append_only;
       delete from agent_actions where agent_run_id = '${seed.runId}';
       delete from agent_runs where id = '${seed.runId}';
       delete from collection_cases where id = '${seed.caseId}';
       delete from invoices where id = '${seed.invoiceId}';
       delete from customers where id = '${seed.customerId}';`,
    );
  });

  test("manager sees audit rows and the entity filter narrows them", async ({ browser }) => {
    const context = await authedContext(browser, "manager");
    const page = await context.newPage();
    await page.goto("/audit");
    await expect(page.getByRole("heading", { name: "Audit" })).toBeVisible();
    await expect(page.getByTestId("audit-table")).toBeVisible();
    await expect(page.getByTestId("audit-table")).toContainText(seed.action);

    await page.getByLabel("Entity type").fill("collection_case");
    await page.getByLabel("Entity id").fill(seed.caseId);
    await page.getByRole("button", { name: "Filter" }).click();
    await page.waitForURL(/\/audit\?.*entity_id=/);

    // Layered: the rows on screen are exactly the API's rows for the same filter.
    const token = await clerkToken(page);
    const { items } = await api<AuditResponse>(
      page,
      token,
      `/audit?entity_type=collection_case&entity_id=${seed.caseId}`,
    );
    expect(items.map((i) => i.action)).toEqual([seed.action]);
    const rows = page.getByTestId("audit-table").locator("[data-testid^=audit-row-]");
    await expect(rows).toHaveCount(items.length);
    const row = page.getByTestId(`audit-row-${items[0].id}`);
    await expect(row).toContainText("agent");
    await expect(row).toContainText("collection_case");

    // Before/after is a plain toggle around <pre> JSON.
    await expect(row.getByTestId("audit-after")).toBeHidden();
    await row.getByText("before / after").click();
    await expect(row.getByTestId("audit-before")).toContainText('"blocker_type": null');
    await expect(row.getByTestId("audit-after")).toContainText('"blocker_type": "missing_po"');
    await context.close();
  });

  test("staff gets the API's denial, rendered plainly", async ({ browser }) => {
    const context = await authedContext(browser, "staff");
    const page = await context.newPage();
    await page.goto("/audit");
    const token = await clerkToken(page);
    const res = await page.request.get(`${API_URL}/audit`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(res.status()).toBe(403);
    const { detail } = (await res.json()) as { detail: string };

    await expect(page.getByTestId("audit-denied")).toContainText(detail);
    await expect(page.getByTestId("audit-table")).toHaveCount(0);
    await context.close();
  });

  test("agent activity tab lists the diagnosis run with model + confidence and nothing more", async ({
    browser,
  }) => {
    const context = await authedContext(browser, "manager");
    const page = await context.newPage();
    await page.goto(`/cases/${seed.caseId}`);
    await page.getByRole("link", { name: "Agent activity" }).click();
    await page.waitForURL(/tab=agent/);

    const token = await clerkToken(page);
    const { items } = await api<AgentRunsResponse>(page, token, `/agent-runs?case_id=${seed.caseId}`);
    expect(items.map((r) => r.id)).toEqual([seed.runId]);
    expect(Object.keys(items[0]).sort()).toEqual(RUN_FIELDS);

    const run = page.getByTestId(`agent-run-${seed.runId}`);
    await expect(run).toContainText("gemini-2.5-flash");
    await expect(run).toContainText("diagnose");
    await expect(run).toContainText("0.87");
    await expect(run).toContainText(stamp); // prompt_version

    await run.getByRole("group").locator("summary").click();
    const steps = run.locator("[data-testid^=agent-step-]");
    await expect(steps).toHaveCount(2);
    await expect(steps.nth(0)).toContainText("get_invoice");
    await expect(steps.nth(1)).toContainText("get_customer");

    // Whitelist: rationale, prompt bodies and tool inputs never reach the screen.
    await expect(page.locator("body")).not.toContainText(SENTINEL);

    const auditLink = page.getByRole("link", { name: "Audit entries" });
    await expect(auditLink).toHaveAttribute(
      "href",
      `/audit?entity_type=collection_case&entity_id=${seed.caseId}`,
    );
    await auditLink.click();
    await expect(page.getByTestId("audit-table")).toContainText(seed.action);
    await context.close();
  });
});
