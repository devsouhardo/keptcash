import { expect, test, type Page } from "@playwright/test";
import { API_URL, requireSandbox } from "../helpers/env";
import { pollForGmailMessage, requireGmailTestMailboxCredentials } from "../helpers/gmail";
import { authedContext } from "../helpers/session";

type CaseDetail = {
  id: string;
  state: string;
  invoice: { number: string };
  draft: { communication_id: string; draft_body: string; sent_body: string | null } | null;
};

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

/**
 * Full send loop against the REAL Gmail sandbox: approve-send through the UI,
 * then poll the test mailbox's own Gmail API until the message lands.
 *
 * Needs a seeded case whose invoice customer's billing CONTACT is the
 * dedicated test mailbox (`E2E_GMAIL_TEST_ADDRESS`). `contacts` has no sync
 * path yet in this codebase — nothing inserts into that table today, QBO
 * customer sync included — so that seed is a one-time manual row, outside
 * this issue's file scope to automate. `E2E_GMAIL_CASE_ID` names it, so this
 * spec never guesses which AWAITING_APPROVAL row is safe to send to a real
 * mailbox (sending to a random synced contact would break the sandbox rule
 * that automated sends go ONLY to the test mailbox).
 */
test.describe("email send loop against the real Gmail sandbox", () => {
  test.beforeAll(() => {
    try {
      requireSandbox();
      requireGmailTestMailboxCredentials();
    } catch (error) {
      test.skip(true, `SKIPPED — ${(error as Error).message}`);
    }
  });

  test("UI approve-send delivers to the test mailbox via the real Gmail API", async ({
    browser,
  }) => {
    const caseId = process.env.E2E_GMAIL_CASE_ID;
    if (!caseId) {
      test.skip(
        true,
        "SKIPPED — E2E_GMAIL_CASE_ID must name a case whose invoice customer's billing " +
          "contact is E2E_GMAIL_TEST_ADDRESS. Contacts have no sync path yet (see this " +
          "issue's PR body), so today that case is seeded by hand against the dev tenant.",
      );
      return;
    }

    const context = await authedContext(browser, "staff");
    const page = await context.newPage();
    await page.goto("/");
    const token = await clerkToken(page);

    const before = await api<CaseDetail>(page, token, `/cases/${caseId}`);
    if (before.state !== "AWAITING_APPROVAL" || !before.draft) {
      test.skip(
        true,
        `SKIPPED — case ${caseId} is not AWAITING_APPROVAL with a draft (state: ${before.state})`,
      );
      return;
    }
    const invoiceNumber = before.invoice.number;
    const sentAfter = Date.now();

    await page.goto(`/approvals?case=${caseId}`);
    await page.getByTestId("send-button").click();
    await expect(page.getByTestId(`approval-row-${caseId}`)).toHaveCount(0);

    // Layered: the server recorded the send and moved the case to CONTACTED.
    await expect
      .poll(async () => (await api<CaseDetail>(page, token, `/cases/${caseId}`)).state)
      .toBe("CONTACTED");

    // The product's own proof: the real message actually reached the mailbox.
    const message = await pollForGmailMessage(invoiceNumber, { after: sentAfter });
    expect(message, "expected the sent email to arrive in the test mailbox").not.toBeNull();
    expect(message?.subject).toContain(invoiceNumber);

    await context.close();
  });
});
