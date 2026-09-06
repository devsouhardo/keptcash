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

async function testMailboxAccessToken(creds: GmailTestCredentials): Promise<string> {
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
  const query = `subject:"${escaped}" after:${afterSeconds}`;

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
        payload?: { headers?: Array<{ name: string; value: string }> };
      };
      const subjectHeader = detailBody.payload?.headers?.find((h) => h.name === "Subject");
      return { id: found.id, subject: subjectHeader?.value ?? "" };
    }
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
  return null;
}
