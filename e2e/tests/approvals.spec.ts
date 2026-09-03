import { expect, test, type Page } from "@playwright/test";
import { API_URL } from "../helpers/env";
import { authedContext } from "../helpers/session";

type CaseItem = {
  id: string;
  state: string;
  invoice: { id: string; number: string; balance_cents: number };
  customer: { name: string };
};
type CaseDetail = CaseItem & {
  draft: { communication_id: string; draft_body: string; sent_body: string | null; reject_reason: string | null } | null;
};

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

async function awaiting(page: Page, token: string): Promise<CaseItem[]> {
  return (await api<{ items: CaseItem[] }>(page, token, "/cases?state=AWAITING_APPROVAL")).items;
}

test.describe("approvals", () => {
  test("edit the draft and send: sent_body carries the edit and the case is CONTACTED", async ({
    browser,
  }) => {
    const context = await authedContext(browser, "staff");
    const page = await context.newPage();
    await page.goto("/");
    const token = await clerkToken(page);
    const queue = await awaiting(page, token);

    await page.goto("/approvals");
    await expect(page.getByRole("heading", { name: "Approvals" })).toBeVisible();
    if (queue.length === 0) {
      await expect(page.getByTestId("approvals-empty")).toBeVisible();
      await context.close();
      return;
    }

    const target = queue[0];
    const detail = await api<CaseDetail>(page, token, `/cases/${target.id}`);
    expect(detail.draft).not.toBeNull();

    // The facts panel is the anchor: every grounded value comes from the API row.
    await page.getByTestId(`approval-row-${target.id}`).click();
    await page.waitForURL(new RegExp(`/approvals\\?case=${target.id}$`));
    const facts = page.getByTestId("facts-panel");
    await expect(facts).toContainText(detail.invoice.number);
    await expect(facts).toContainText(usd(detail.invoice.balance_cents));
    await expect(facts).toContainText(detail.customer.name);

    const editor = page.getByTestId("draft-editor");
    await expect(editor).toHaveValue(detail.draft!.draft_body);
    const marker = `E2E-EDIT-${Date.now()}`;
    await editor.fill(`${detail.draft!.draft_body}\n${marker}\n`);
    await page.getByTestId("send-button").click();

    // Optimistic: the case leaves the queue; the next one (or the empty state) shows.
    await expect(page.getByTestId(`approval-row-${target.id}`)).toHaveCount(0);

    // Layered: the server recorded the edit and moved the state.
    await expect
      .poll(async () => (await api<CaseDetail>(page, token, `/cases/${target.id}`)).state)
      .toBe("CONTACTED");
    const after = await api<CaseDetail>(page, token, `/cases/${target.id}`);
    expect(after.draft?.sent_body).toContain(marker);
    expect(after.draft?.sent_body).not.toBe(after.draft?.draft_body);

    await context.close();
  });

  test("reject requires a reason and stores it", async ({ browser }) => {
    const context = await authedContext(browser, "staff");
    const page = await context.newPage();
    await page.goto("/");
    const token = await clerkToken(page);
    const queue = await awaiting(page, token);
    test.skip(queue.length === 0, "no case awaiting approval in this environment");

    const target = queue[0];
    await page.goto(`/approvals?case=${target.id}`);
    // Client-side guard: an empty reason never reaches the API.
    await expect(page.getByTestId("reject-button")).toBeDisabled();
    const reason = `E2E reject ${Date.now()}`;
    await page.getByTestId("reject-reason").fill(reason);
    await page.getByTestId("reject-button").click();
    await expect(page.getByTestId(`approval-row-${target.id}`)).toHaveCount(0);

    await expect
      .poll(async () => (await api<CaseDetail>(page, token, `/cases/${target.id}`)).state)
      .toBe("DIAGNOSING");
    const after = await api<CaseDetail>(page, token, `/cases/${target.id}`);
    expect(after.draft?.reject_reason).toBe(reason);

    await context.close();
  });
});
