import { expect, test } from "../helpers/test";
import { api, auditFor, signedIn, type CaseDetail, type Signed } from "../helpers/api";
import { requireSandbox } from "../helpers/env";
import {
  fetchOriginalHeaders,
  pollForGmailMessage,
  requireGmailTestMailboxCredentials,
  sendGmailReply,
  testMailboxAccessToken,
} from "../helpers/gmail";
import { sql } from "../helpers/db";
import { Seed } from "../helpers/seed";

/**
 * The mail loop through the tenant's Nylas mailbox (#140), live: a staffer
 * approves a draft in the UI, the worker sends it via Nylas to the dedicated
 * test mailbox, the customer replies from there, and nylas_poll ingests the
 * reply onto the case. Then the AI half: the reply is classified and routed
 * (needs the LLM; fails with its exact error when that is not reachable).
 *
 * Prerequisites (each named in the skip): the sandbox guard, the test
 * mailbox's own OAuth grant, and a connected Nylas mailbox on the dev tenant
 * (Integrations → "Create hosted mailbox", or connect-sandbox).
 */

const MAIL_ARRIVAL_MS = 4 * 60_000;
const INGEST_MS = 6 * 60_000; // nylas_poll every 2 min
const CLASSIFY_MS = 3 * 60_000;

let s: Signed;
let auditor: Signed;
let seed: Seed;

test.describe.configure({ mode: "serial" });
test.use({ video: "on", trace: "on" });

test.describe("mail loop via Nylas", () => {
  test.beforeAll(async ({ browser }) => {
    const missing: string[] = [];
    for (const check of [requireSandbox, requireGmailTestMailboxCredentials]) {
      try {
        check();
      } catch (error) {
        missing.push((error as Error).message);
      }
    }
    test.skip(missing.length > 0, `SKIPPED — ${missing.join("; ")}`);
    s = await signedIn(browser, "staff");
    auditor = await signedIn(browser, "manager");
    seed = new Seed(s.tenantId);
    const nylas = (await api<{ items: Array<{ provider: string; status: string }> }>(s.page, "/integrations")).items.find((i) => i.provider === "nylas");
    test.skip(nylas?.status !== "connected", "SKIPPED — the dev tenant has no connected Nylas mailbox (GET /integrations)");
  });
  test.afterAll(async () => {
    seed?.cleanup();
    await s?.context.close();
    await auditor?.context.close();
  });

  test("approve in the UI → sent through Nylas → arrives → the customer's reply is ingested onto the case → classified", async () => {
    test.setTimeout(MAIL_ARRIVAL_MS + INGEST_MS + CLASSIFY_MS + 60_000);
    const { page } = s;
    const { gmailAddress } = requireSandbox();
    const customer = seed.customer();
    // The ONLY address automated sends may reach is the test mailbox; it is the customer's billing contact.
    seed.contact(customer.id, { email: gmailAddress, isBilling: true });
    const invoice = seed.invoice(customer.id, { amountCents: 12_300, dueDaysAgo: 14, poReference: "PO-N1" });
    const caseId = seed.case(invoice.id, { state: "AWAITING_APPROVAL", blockerType: "forgetfulness", blockerConfidence: 0.8 });
    const draftId = seed.communication(caseId, {
      direction: "outbound",
      draftBody: `Subject: Invoice ${invoice.number} is 14 days overdue\n\nHi, a friendly reminder that invoice ${invoice.number} is past due. Could you let us know when to expect payment?`,
    });
    const sentAfter = Date.now();

    await page.goto(`/approvals?case=${caseId}`);
    await page.getByTestId("send-button").click();
    await expect(page.getByTestId(`approval-row-${caseId}`)).toHaveCount(0);
    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${caseId}`)).state).toBe("CONTACTED");

    // The worker's send_email job: a Nylas grant wins over Gmail; the audit row
    // names the provider. A failed job is reported with its own error at once.
    await expect
      .poll(async () => {
        const sent = (await auditFor(auditor.page, "communication", draftId)).find((e) => e.action === "email_sent");
        if (sent) return sent.after?.mail_provider ?? null;
        const job = sql(`select status || ': ' || coalesce(last_error, '') from jobs where kind = 'send_email' and payload->>'communication_id' = '${draftId}'`);
        if (job.startsWith("failed")) throw new Error(`send_email ${job}`);
        return null;
      }, { timeout: MAIL_ARRIVAL_MS, intervals: [5_000], message: "waiting for the worker's send_email job" })
      .toBe("nylas");
    expect(sql(`select thread_id is not null from communications where id = '${draftId}'`)).toBe("t");

    const message = await pollForGmailMessage(invoice.number, { after: sentAfter - 60_000, timeoutMs: MAIL_ARRIVAL_MS });
    expect(message, "the Nylas send must reach the test mailbox").not.toBeNull();
    if (message!.labels.includes("SPAM")) {
      // Delivered, but to Spam: the planning pack's deliverability risk (§16), surfaced not hidden.
      test.info().annotations.push({ type: "deliverability", description: `the Nylas-hosted mailbox's send landed in the test mailbox's Spam folder (labels: ${message!.labels.join(",")})` });
      console.warn(`[nylas-loop] send from the hosted mailbox landed in SPAM — deliverability finding`);
    }

    const token = await testMailboxAccessToken(requireGmailTestMailboxCredentials());
    const original = await fetchOriginalHeaders(token, message!.id);
    await sendGmailReply(token, message!.id, original, `Thanks — we will pay invoice ${invoice.number} in full next Friday.`);

    let inboundId = "";
    await expect
      .poll(async () => {
        const { items } = await api<{ items: Array<{ id: string; direction: string }> }>(page, `/communications?case_id=${caseId}`);
        const inbound = items.find((c) => c.direction === "inbound");
        if (inbound) inboundId = inbound.id;
        return inbound?.id ?? null;
      }, { timeout: INGEST_MS, intervals: [10_000], message: "waiting for nylas_poll to ingest the reply" })
      .not.toBeNull();
    await page.goto(`/communications?case_id=${caseId}`);
    await expect(page.getByTestId(`direction-${inboundId}`)).toHaveText("Inbound");
    await expect(page.getByTestId(`body-${inboundId}`)).toContainText("next Friday");

    // The AI half: classify_reply → route_reply. If the LLM is unreachable the
    // job's own error is the failure message — that is the service to plug in.
    await expect
      .poll(async () => {
        const classified = (await api<{ items: Array<{ id: string; classification: string | null }> }>(page, `/communications?case_id=${caseId}`)).items.find((c) => c.id === inboundId)?.classification;
        if (classified) return classified;
        const failure = sql(`select last_error from jobs where kind = 'classify_reply' and payload->>'communication_id' = '${inboundId}' and status = 'failed'`);
        if (failure) throw new Error(`classify_reply failed: ${failure}`);
        return null;
      }, { timeout: CLASSIFY_MS, intervals: [5_000], message: "waiting for classify_reply" })
      .toBe("PAYMENT_SCHEDULED");
    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${caseId}`)).state, { timeout: 60_000 }).toBe("PROMISE_TO_PAY");
  });
});
