import { execFileSync } from "node:child_process";
import { expect, test, type Page } from "@playwright/test";
import { API_URL } from "../helpers/env";
import { authedContext } from "../helpers/session";

/**
 * Communications screen (#30): the per-case thread — outbound draft/sent
 * (with an edited indicator when the sent text differs) and inbound replies
 * with their classification label + confidence.
 *
 * Seeds its own case and communications straight into Postgres (unique
 * `e2e-<ts>` tag) so the thread is deterministic rather than depending on
 * the real Gmail reply pipeline having run.
 */
const DATABASE_URL = process.env.DATABASE_URL ?? "postgresql://app:app@localhost:5433/keptcash";

function sql(statements: string): void {
  execFileSync("psql", [DATABASE_URL, "-Atq", "-v", "ON_ERROR_STOP=1", "-c", statements], {
    encoding: "utf8",
  });
}

type Seed = {
  caseId: string;
  outboundId: string;
  inboundId: string;
  draftBody: string;
  sentBody: string;
  replyBody: string;
};

function seedThread(tenantId: string): Seed {
  const tag = `e2e-${Date.now()}`;
  const customerId = crypto.randomUUID();
  const invoiceId = crypto.randomUUID();
  const caseId = crypto.randomUUID();
  const outboundId = crypto.randomUUID();
  const inboundId = crypto.randomUUID();
  const draftBody = `Hi ${tag}, your invoice is overdue.`;
  const sentBody = `Hi ${tag} team, your invoice is overdue. Please remit promptly.`;
  const replyBody = `${tag}: we will pay next week.`;
  sql(`
    insert into customers (id, tenant_id, qbo_id, name, synced_at)
    values ('${customerId}', '${tenantId}', 'c-${customerId}', '${tag} Co', now());
    insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents, balance_cents,
                          issued_date, due_date, status, synced_at)
    values ('${invoiceId}', '${tenantId}', '${customerId}', 'i-${invoiceId}', '${tag}',
            10000, 10000, '2026-01-01', '2026-02-01', 'Open', now());
    insert into collection_cases (id, tenant_id, invoice_id, state)
    values ('${caseId}', '${tenantId}', '${invoiceId}', 'CONTACTED');
    insert into communications (id, tenant_id, case_id, direction, draft_body, sent_body, occurred_at)
    values ('${outboundId}', '${tenantId}', '${caseId}', 'outbound', '${draftBody}', '${sentBody}',
            now() - interval '1 day');
    insert into communications (id, tenant_id, case_id, direction, sent_body, classification,
                                classification_confidence, occurred_at)
    values ('${inboundId}', '${tenantId}', '${caseId}', 'inbound', '${replyBody}',
            'PAYMENT_SCHEDULED', 0.91, now());
  `);
  return { caseId, outboundId, inboundId, draftBody, sentBody, replyBody };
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

test.describe("communications", () => {
  test("inbound reply renders with its classification label; edited outbound shows the edit indicator", async ({
    browser,
  }) => {
    const context = await authedContext(browser, "staff");
    const page = await context.newPage();
    await page.goto("/");
    const token = await clerkToken(page);
    const { tenant_id } = await api<{ tenant_id: string }>(page, token, "/me");
    const s = seedThread(tenant_id);

    await page.goto(`/communications?case_id=${s.caseId}`);
    await expect(page.getByRole("heading", { name: /Communications/ })).toBeVisible();

    const outboundItem = page.getByTestId(`thread-item-${s.outboundId}`);
    await expect(outboundItem).toContainText(s.sentBody);
    await expect(page.getByTestId(`edited-${s.outboundId}`)).toBeVisible();

    const inboundItem = page.getByTestId(`thread-item-${s.inboundId}`);
    await expect(inboundItem).toContainText(s.replyBody);
    await expect(page.getByTestId(`classification-${s.inboundId}`)).toContainText("PAYMENT_SCHEDULED");
    await expect(page.getByTestId(`confidence-${s.inboundId}`)).toHaveText("0.91");
    // Above the confidence floor: not marked low-confidence.
    await expect(page.getByTestId(`low-confidence-${s.inboundId}`)).toHaveCount(0);
    await expect(page.getByTestId(`edited-${s.inboundId}`)).toHaveCount(0);

    await context.close();
  });

  test("a low-confidence classification is visibly marked", async ({ browser }) => {
    const context = await authedContext(browser, "staff");
    const page = await context.newPage();
    await page.goto("/");
    const token = await clerkToken(page);
    const { tenant_id } = await api<{ tenant_id: string }>(page, token, "/me");
    const s = seedThread(tenant_id);
    const lowConfId = crypto.randomUUID();
    sql(`
      insert into communications (id, tenant_id, case_id, direction, sent_body, classification,
                                  classification_confidence, occurred_at)
      values ('${lowConfId}', '${tenant_id}', '${s.caseId}', 'inbound', 'not sure what this means',
              'GENERAL_QUERY', 0.4, now() + interval '1 minute');
    `);

    await page.goto(`/communications?case_id=${s.caseId}`);
    await expect(page.getByTestId(`low-confidence-${lowConfId}`)).toBeVisible();

    await context.close();
  });
});
