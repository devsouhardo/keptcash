/**
 * Polls the REAL Gmail API for a message in the dedicated test mailbox
 * (`E2E_GMAIL_TEST_ADDRESS`) — the recipient's side of the send loop, so it
 * needs that mailbox's OWN OAuth grant. That is deliberately a different
 * credential from the tenant's connected sending mailbox in `integrations`
 * (Fernet-encrypted, server-side, refreshed by `gmail_access_token()`):
 * this one lives only in the e2e environment and reads the mailbox from
 * outside the app, the same way a human checking their inbox would.
 *
 * Reuses the backend's own OAuth client (`GOOGLE_CLIENT_ID` /
 * `GOOGLE_CLIENT_SECRET`, already required for `/integrations/gmail/connect`
 * to work at all) plus one new credential, `E2E_GMAIL_TEST_REFRESH_TOKEN` —
 * a refresh token for the test mailbox's own inbox, minted once via the
 * OAuth consent screen and stored in Doppler/CI secrets like every other
 * e2e credential (see docs/TESTING.md).
 */

const GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token";
const GMAIL_API_URL = "https://gmail.googleapis.com/gmail/v1";

export interface GmailTestCredentials {
  clientId: string;
  clientSecret: string;
  refreshToken: string;
}

export function requireGmailTestMailboxCredentials(): GmailTestCredentials {
  const clientId = process.env.GOOGLE_CLIENT_ID;
  const clientSecret = process.env.GOOGLE_CLIENT_SECRET;
  const refreshToken = process.env.E2E_GMAIL_TEST_REFRESH_TOKEN;
  if (!clientId || !clientSecret || !refreshToken) {
    throw new Error(
      "Gmail e2e needs GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET and " +
        "E2E_GMAIL_TEST_REFRESH_TOKEN — an OAuth grant for the TEST MAILBOX'S OWN " +
        "inbox (distinct from the tenant's connected sending mailbox); see docs/TESTING.md.",
    );
  }
  return { clientId, clientSecret, refreshToken };
}

export async function testMailboxAccessToken(creds: GmailTestCredentials): Promise<string> {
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

export interface PolledGmailMessage {
  id: string;
  subject: string;
  /** Gmail's labels on the message; "SPAM" here is a deliverability finding, not a delivery failure. */
  labels: string[];
}

/**
 * Polls the test mailbox's inbox for a message with `subjectContains` in its
 * subject, received after `after` (epoch ms). Returns null on timeout rather
 * than throwing — the caller decides what "never arrived" means.
 */
export async function pollForGmailMessage(
  subjectContains: string,
  options: { after: number; timeoutMs?: number; intervalMs?: number },
): Promise<PolledGmailMessage | null> {
  const creds = requireGmailTestMailboxCredentials();
  const timeoutMs = options.timeoutMs ?? 120_000;
  const intervalMs = options.intervalMs ?? 5_000;
  const deadline = Date.now() + timeoutMs;
  const afterSeconds = Math.floor(options.after / 1000);
  const token = await testMailboxAccessToken(creds);

  const escaped = subjectContains.replace(/"/g, '\\"');
  // in:anywhere: a message filed under Spam still ARRIVED; the caller decides what that means.
  const query = `in:anywhere subject:"${escaped}" after:${afterSeconds}`;

  while (Date.now() < deadline) {
    const listRes = await fetch(
      `${GMAIL_API_URL}/users/me/messages?${new URLSearchParams({ q: query }).toString()}`,
      { headers: { Authorization: `Bearer ${token}` } },
    );
    if (!listRes.ok) {
      throw new Error(`Gmail message search failed: ${listRes.status} ${await listRes.text()}`);
    }
    const listBody = (await listRes.json()) as { messages?: Array<{ id: string }> };
    const found = listBody.messages?.[0];
    if (found) {
      const detailRes = await fetch(
        `${GMAIL_API_URL}/users/me/messages/${found.id}?format=metadata&metadataHeaders=Subject`,
        { headers: { Authorization: `Bearer ${token}` } },
      );
      if (!detailRes.ok) {
        throw new Error(`Gmail message fetch failed: ${detailRes.status}`);
      }
      const detailBody = (await detailRes.json()) as {
        labelIds?: string[];
        payload?: { headers?: Array<{ name: string; value: string }> };
      };
      const subjectHeader = detailBody.payload?.headers?.find((h) => h.name === "Subject");
      return { id: found.id, subject: subjectHeader?.value ?? "", labels: detailBody.labelIds ?? [] };
    }
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
  return null;
}

export interface OriginalHeaders {
  messageId: string;
  from: string;
  subject: string;
}

/**
 * Reads the RFC822 Message-ID/From/Subject off the ORIGINAL send, as seen
 * from the test mailbox's own copy — needed so a reply threads correctly on
 * both sides (and, critically, on the tenant's own sending mailbox, which is
 * what `gmail_poll` actually re-fetches).
 */
export async function fetchOriginalHeaders(
  token: string,
  gmailMessageId: string,
): Promise<OriginalHeaders> {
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
export async function sendGmailReply(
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
