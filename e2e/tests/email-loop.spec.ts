import { expect, test, type Page } from "@playwright/test";
import { API_URL, requireSandbox } from "../helpers/env";
import { pollForGmailMessage, requireGmailTestMailboxCredentials } from "../helpers/gmail";
import { authedContext, clerkToken } from "../helpers/session";

const GMAIL_API_URL = "https://gmail.googleapis.com/gmail/v1";
const GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token";

type CaseDetail = {
  id: string;
  state: string;
  invoice: { number: string };
  draft: { communication_id: string; draft_body: string; sent_body: string | null } | null;
};

// Fetches a fresh Clerk token per call (~60s lifetime) rather than reusing one
// captured earlier, since pollForReplyIngested below polls for minutes.
async function api<T>(page: Page, path: string): Promise<T> {
  const token = await clerkToken(page);
  const res = await page.request.get(`${API_URL}${path}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(res.ok(), await res.text()).toBe(true);
  return (await res.json()) as T;
}

/**
 * A second, independent token fetch for the test mailbox (#25). `helpers/gmail.ts`
 * keeps its own token-refresh private and is outside this issue's file scope, and
 * sending a reply is a new capability distinct from "poll for a message" — so this
 * gets its own minimal copy rather than reaching into that helper.
 */
async function testMailboxAccessToken(): Promise<string> {
  const creds = requireGmailTestMailboxCredentials();
  const res = await fetch(GOOGLE_TOKEN_URL, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      client_id: creds.clientId,
      client_secret: creds.clientSecret,
      refresh_token: creds.refreshToken,
      grant_type: "refresh_token",
    }),
  });
  if (!res.ok) {
    throw new Error(`Gmail test-mailbox token refresh failed: ${res.status} ${await res.text()}`);
  }
  const body = (await res.json()) as { access_token?: string };
  if (!body.access_token) {
    throw new Error("Gmail test-mailbox token refresh omitted access_token");
  }
  return body.access_token;
}

interface OriginalHeaders {
  messageId: string;
  from: string;
  subject: string;
}

/** Reads the RFC822 Message-ID/From/Subject off the ORIGINAL send, as seen from
 * the test mailbox's own copy — needed so the reply threads correctly on both
 * sides (and, critically, on the tenant's own sending mailbox, which is what
 * `gmail_poll` actually re-fetches). */
async function fetchOriginalHeaders(token: string, gmailMessageId: string): Promise<OriginalHeaders> {
  const res = await fetch(
    `${GMAIL_API_URL}/users/me/messages/${gmailMessageId}?format=metadata` +
      "&metadataHeaders=Message-ID&metadataHeaders=From&metadataHeaders=Subject",
    { headers: { Authorization: `Bearer ${token}` } },
  );
  if (!res.ok) {
    throw new Error(`Gmail original-message fetch failed: ${res.status} ${await res.text()}`);
  }
  const body = (await res.json()) as {
    payload?: { headers?: Array<{ name: string; value: string }> };
  };
  const headers = body.payload?.headers ?? [];
  const find = (name: string) =>
    headers.find((h) => h.name.toLowerCase() === name.toLowerCase())?.value;
  const messageId = find("Message-ID");
  const from = find("From");
  const subject = find("Subject");
  if (!messageId || !from || !subject) {
    throw new Error("Original message is missing Message-ID/From/Subject headers");
  }
  return { messageId, from, subject };
}

/**
 * Sends an in-thread reply FROM the test mailbox, as the customer would.
 * `threadId` is the test mailbox's own id for the conversation (the polled
 * message's own id); `In-Reply-To`/`References` carry the ORIGINAL message's
 * RFC822 Message-ID so Gmail threads the reply back into the SAME thread id
 * on the tenant's sending mailbox — the id `gmail_poll` already has on file
 * as `communications.gmail_message_id`.
 */
async function sendGmailReply(
  token: string,
  threadId: string,
  original: OriginalHeaders,
  body: string,
): Promise<void> {
  const subject = original.subject.toLowerCase().startsWith("re:")
    ? original.subject
    : `Re: ${original.subject}`;
  const raw = [
    `To: ${original.from}`,
    `Subject: ${subject}`,
    `In-Reply-To: ${original.messageId}`,
    `References: ${original.messageId}`,
    "Content-Type: text/plain; charset=utf-8",
    "",
    body,
  ].join("\r\n");
  const encoded = Buffer.from(raw, "utf-8")
    .toString("base64")
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/, "");
  const res = await fetch(`${GMAIL_API_URL}/users/me/messages/send`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify({ raw: encoded, threadId }),
  });
  if (!res.ok) {
    throw new Error(`Gmail reply send failed: ${res.status} ${await res.text()}`);
  }
}

interface AuditItem {
  action: string;
  after: { case_id?: string; gmail_message_id?: string } | null;
}

/**
 * Polls the app's own audit trail for `gmail_poll`'s `reply_ingested` event on
 * this case. There is no dedicated "list a case's communications" endpoint
 * (outside this issue's file scope to add), so `/audit` — already exposed and
 * already tenant/entity-filterable — is the API-observable proof that the
 * real reply round-tripped into `communications`, mirroring how the send half
 * proves itself via case `state`.
 */
async function pollForReplyIngested(
  page: Page,
  caseId: string,
  options: { timeoutMs?: number; intervalMs?: number },
): Promise<AuditItem | null> {
  const timeoutMs = options.timeoutMs ?? 240_000;
  const intervalMs = options.intervalMs ?? 10_000;
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const { items } = await api<{ items: AuditItem[] }>(
      page,
      "/audit?entity_type=communication&limit=100",
    );
    const found = items.find(
      (item) => item.action === "reply_ingested" && item.after?.case_id === caseId,
    );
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
    const token = await clerkToken(page);
    const probe = await page.request.get(`${API_URL}/cases/${caseId}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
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
    const message = await pollForGmailMessage(invoiceNumber, { after: sentAfter });
    expect(message, "expected the sent email to arrive in the test mailbox").not.toBeNull();
    expect(message?.subject).toContain(invoiceNumber);

    // #25: reply from the test mailbox, in-thread, exactly as the customer would —
    // then prove the reply round-trips into `communications` via the app's own API.
    const mailboxToken = await testMailboxAccessToken();
    const original = await fetchOriginalHeaders(mailboxToken, message!.id);
    await sendGmailReply(
      mailboxToken,
      message!.id,
      original,
      `Thanks — we'll pay invoice ${invoiceNumber} by Friday.`,
    );

    const managerContext = await authedContext(browser, "manager");
    const managerPage = await managerContext.newPage();
    await managerPage.goto("/");
    const ingested = await pollForReplyIngested(managerPage, caseId, {});
    expect(
      ingested,
      "expected the reply to be ingested onto the case within gmail_poll's window",
    ).not.toBeNull();
    await managerContext.close();

    await context.close();
  });
});
