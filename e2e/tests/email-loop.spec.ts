import { type Page } from "@playwright/test";
import { expect, test } from "../helpers/test";
import { api, apiRequest, signedIn } from "../helpers/api";
import { requireSandbox } from "../helpers/env";
import {
  fetchOriginalHeaders,
  pollForGmailMessage,
  requireGmailTestMailboxCredentials,
  sendGmailReply,
  testMailboxAccessToken,
} from "../helpers/gmail";
import { Seed } from "../helpers/seed";
import { authedContext } from "../helpers/session";

type CaseDetail = {
  id: string;
  state: string;
  invoice: { number: string };
  draft: { communication_id: string; draft_body: string; sent_body: string | null } | null;
};

type AuditItem = { action: string; after: { case_id?: string; gmail_message_id?: string } | null };

/**
 * Polls the app's own audit trail for `gmail_poll`'s `reply_ingested` event on
 * this case — the API-observable proof that the real reply round-tripped into
 * `communications`, mirroring how the send half proves itself via case `state`.
 *
 * Queues `gmail_poll` itself each pass rather than waiting out worker.py's
 * 2-minute schedule for it: same job, same handler, same assertion, minutes
 * sooner. This used to default to a 240s budget under playwright.config.ts's
 * 60s per-test cap, so it could never return — the test died by timeout on
 * every run, and the retry then skipped at the AWAITING_APPROVAL guard, which
 * Playwright reports as "flaky" and exits 0 on. It has never actually passed.
 */
async function pollForReplyIngested(
  page: Page,
  caseId: string,
  seed: Seed,
  options: { timeoutMs?: number; intervalMs?: number } = {},
): Promise<AuditItem | null> {
  const timeoutMs = options.timeoutMs ?? 60_000;
  const intervalMs = options.intervalMs ?? 5_000; // the worker's own pass; faster just queues duplicates
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    seed.job("gmail_poll");
    const { items } = await api<{ items: AuditItem[] }>(page, "/audit?entity_type=communication&limit=100");
    const found = items.find((item) => item.action === "reply_ingested" && item.after?.case_id === caseId);
    if (found) return found;
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
  return null;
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

  test("UI approve-send delivers to the test mailbox, and a reply round-trips back onto the case", async ({
    browser,
  }) => {
    // The bug was never that the budgets were big — it was that they were
    // bigger than the 60s cap they ran under, so neither poll could return.
    // Real mail to Gmail can take a minute, so keep them generous and make the
    // test timeout contain them: 90s arrival + 60s ingest + real UI/worker
    // steps, with headroom. The happy path still finishes in well under a
    // minute; what changes is that a slow round trip is now waited out and
    // asserted rather than guaranteed to time out.
    test.setTimeout(240_000);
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

    // That case is seeded by hand and `dev-local.sh db-reset` drops it, so a
    // stale E2E_GMAIL_CASE_ID is a missing prerequisite exactly like the ones
    // above — not a product failure. Say so the way they do, rather than
    // failing the run on an opaque "Case not found" from the helper's assert.
    const probe = await apiRequest(page, "GET", `/cases/${caseId}`);
    if (probe.status() === 404) {
      test.skip(
        true,
        `SKIPPED — E2E_GMAIL_CASE_ID names case ${caseId}, which does not exist in this ` +
          "database (a db-reset drops it). Re-seed the case against the dev tenant and " +
          "update the secret, or run acceptance.spec.ts, which builds the same send loop " +
          "from scratch against the QBO sandbox.",
      );
      return;
    }
    expect(probe.ok(), await probe.text()).toBe(true);
    const before = (await probe.json()) as CaseDetail;
    if (before.state !== "AWAITING_APPROVAL" || !before.draft) {
      // On a RETRY this is not a missing prerequisite: the previous attempt
      // already sent from this case and moved it to CONTACTED. Skipping here
      // is what let a genuine failure report as "flaky" and exit 0, so this
      // spec could never fail CI. Fail on the retry instead, and say why.
      expect(
        test.info().retry,
        `case ${caseId} is ${before.state}, not AWAITING_APPROVAL — the previous attempt ` +
          "consumed it. The real failure is in that attempt's output, above.",
      ).toBe(0);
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
      .poll(async () => (await api<CaseDetail>(page, `/cases/${caseId}`)).state)
      .toBe("CONTACTED");

    // The product's own proof: the real message actually reached the mailbox.
    const message = await pollForGmailMessage(invoiceNumber, { after: sentAfter, timeoutMs: 90_000 });
    expect(message, "expected the sent email to arrive in the test mailbox").not.toBeNull();
    expect(message?.subject).toContain(invoiceNumber);

    // #25: reply from the test mailbox, in-thread, exactly as the customer would —
    // then prove the reply round-trips into `communications` via the app's own API.
    const mailboxToken = await testMailboxAccessToken(requireGmailTestMailboxCredentials());
    const original = await fetchOriginalHeaders(mailboxToken, message!.id);
    await sendGmailReply(
      mailboxToken,
      message!.id,
      original,
      `Thanks — we'll pay invoice ${invoiceNumber} by Friday.`,
    );

    // signedIn, not authedContext: Seed needs the tenant the API resolves for
    // this user so it can queue gmail_poll against it.
    const manager = await signedIn(browser, "manager");
    const ingested = await pollForReplyIngested(manager.page, caseId, new Seed(manager.tenantId));
    expect(
      ingested,
      "expected the reply to be ingested onto the case within gmail_poll's window",
    ).not.toBeNull();
    await manager.context.close();

    await context.close();
  });
});
