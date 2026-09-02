export const API_URL = process.env.API_URL ?? "http://localhost:8000";

/**
 * Hard guard for specs that touch external services: this suite runs against
 * REAL sandbox accounts (QBO sandbox company, a dedicated Gmail test address),
 * never against live credentials or a real customer mailbox.
 *
 * Specs that need externals call requireSandbox() in beforeAll and SKIP with a
 * loud message when creds are absent — they must never silently pass.
 */
/**
 * The QBO half of the sandbox guard, for specs that touch QuickBooks but not
 * Gmail. Keeps the production-company refusal verbatim; it only drops the
 * unrelated mailbox requirement, so nothing is weakened.
 */
export function requireQboSandbox(): { qboRealmId: string } {
  if (process.env.QBO_ENVIRONMENT && process.env.QBO_ENVIRONMENT !== "sandbox") {
    throw new Error(
      `REFUSING TO RUN: QBO_ENVIRONMENT is '${process.env.QBO_ENVIRONMENT}', not 'sandbox'. ` +
        "E2e must never touch a production QuickBooks company.",
    );
  }
  const qboRealmId = process.env.E2E_QBO_SANDBOX_REALM_ID;
  if (!qboRealmId) {
    throw new Error(
      "QBO e2e needs E2E_QBO_SANDBOX_REALM_ID (see docs/TESTING.md for how the team " +
        "shares sandbox credentials).",
    );
  }
  return { qboRealmId };
}

export function requireSandbox(): { qboRealmId: string; gmailAddress: string } {
  if (process.env.QBO_ENVIRONMENT && process.env.QBO_ENVIRONMENT !== "sandbox") {
    throw new Error(
      `REFUSING TO RUN: QBO_ENVIRONMENT is '${process.env.QBO_ENVIRONMENT}', not 'sandbox'. ` +
        "E2e must never touch a production QuickBooks company.",
    );
  }
  const qboRealmId = process.env.E2E_QBO_SANDBOX_REALM_ID;
  const gmailAddress = process.env.E2E_GMAIL_TEST_ADDRESS;
  if (!qboRealmId || !gmailAddress) {
    throw new Error(
      "External-service e2e needs E2E_QBO_SANDBOX_REALM_ID and E2E_GMAIL_TEST_ADDRESS " +
        "(see docs/TESTING.md for how the team shares sandbox credentials).",
    );
  }
  if (!gmailAddress.includes("+test") && !gmailAddress.includes("test")) {
    throw new Error(
      `REFUSING TO RUN: '${gmailAddress}' does not look like a dedicated test mailbox.`,
    );
  }
  return { qboRealmId, gmailAddress };
}
