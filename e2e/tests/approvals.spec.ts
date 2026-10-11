import { expect, test } from "../helpers/test";
import { api, apiPost, apiRequest, auditFor, signedIn, usd, type CaseDetail, type Signed } from "../helpers/api";
import { sql } from "../helpers/db";
import { Seed } from "../helpers/seed";

/**
 * The human-send gate (#21): every way a staffer can leave the approval
 * screen — send verbatim, edit then send, reject with a reason, abandon an
 * edit, double-submit, act on a case that moved under them — on drafts this
 * spec seeds itself (no LLM needed to reach the queue).
 *
 * Sending enqueues the real `send_email` job; the seeded customer has no
 * billing contact, so the worker refuses to send (golden rule: recipients are
 * synced contacts only) and no real mail ever leaves.
 */

type Queue = { items: Array<{ id: string }> };

let seed: Seed;
let s: Signed;
let auditor: Signed; // the audit log is manager+; staff drives, the manager reads the trail
let customer: { id: string; name: string };

function draftFor(number: string): string {
  return `Subject: Invoice ${number} is overdue\n\nHi, invoice ${number} is past due. Please remit.`;
}

/** One AWAITING_APPROVAL case with a grounded-looking draft in the queue. */
function awaitingCase(opts: { withDraft?: boolean } = {}) {
  const invoice = seed.invoice(customer.id, { amountCents: 25_000, dueDaysAgo: 12, poReference: "PO-9" });
  const caseId = seed.case(invoice.id, {
    state: "AWAITING_APPROVAL",
    blockerType: "forgetfulness",
    blockerConfidence: 0.8,
    evidence: [{ entity: "invoice", id: invoice.id, field: "due_date", note: "12 days overdue" }],
  });
  const communicationId =
    opts.withDraft === false
      ? null
      : seed.communication(caseId, { direction: "outbound", draftBody: draftFor(invoice.number) });
  return { caseId, invoice, communicationId, draft: draftFor(invoice.number) };
}

test.describe("approvals", () => {
  test.beforeAll(async ({ browser }) => {
    s = await signedIn(browser, "staff");
    auditor = await signedIn(browser, "manager");
    seed = new Seed(s.tenantId);
    customer = seed.customer();
  });

  test.afterAll(async () => {
    seed.cleanup();
    await s.context.close();
    await auditor.context.close();
  });

  test("queue rows carry the facts; a deep link selects a case and clicking another row switches the editor", async () => {
    const { page } = s;
    const a = awaitingCase();
    const b = awaitingCase();

    await page.goto(`/approvals?case=${b.caseId}`);
    await expect(page.getByRole("heading", { name: "Approvals" })).toBeVisible();
    const { items } = await api<Queue>(page, "/cases?state=AWAITING_APPROVAL");
    expect(items.map((i) => i.id)).toEqual(expect.arrayContaining([a.caseId, b.caseId]));

    const rowB = page.getByTestId(`approval-row-${b.caseId}`);
    await expect(rowB).toHaveAttribute("aria-current", "true");
    await expect(rowB).toContainText(customer.name);
    await expect(rowB).toContainText(b.invoice.number);
    await expect(rowB).toContainText(usd(25_000));
    await expect(rowB).toContainText("forgetfulness");
    await expect(page.getByTestId("draft-editor")).toHaveValue(b.draft);
    const facts = page.getByTestId("facts-panel");
    await expect(facts).toContainText(b.invoice.number);
    await expect(facts).toContainText(usd(25_000));
    await expect(facts).toContainText(customer.name);
    await expect(page.getByTestId("evidence-0")).toContainText("12 days overdue");

    await page.getByTestId(`approval-row-${a.caseId}`).click();
    await page.waitForURL(new RegExp(`/approvals\\?case=${a.caseId}$`));
    await expect(page.getByTestId(`approval-row-${a.caseId}`)).toHaveAttribute("aria-current", "true");
    await expect(rowB).not.toHaveAttribute("aria-current", "true");
    await expect(page.getByTestId("draft-editor")).toHaveValue(a.draft);

    // A deep link to a case that is not awaiting approval falls back to a real row.
    await page.goto("/approvals?case=00000000-0000-4000-8000-000000000000");
    await expect(page.locator("[data-testid^=approval-row-][aria-current=true]")).toHaveCount(1);
    await expect(page.getByTestId("approval-editor")).toBeVisible();
  });

  test("send verbatim: sent_body equals the draft, was_edited is false, the case is CONTACTED and the thread shows no edit badge", async () => {
    const { page } = s;
    const c = awaitingCase();
    await page.goto(`/approvals?case=${c.caseId}`);
    await expect(page.getByTestId("draft-editor")).toHaveValue(c.draft);
    await page.getByTestId("send-button").click();
    await expect(page.getByTestId("toast")).toContainText(`Sent to ${customer.name}`);
    await expect(page.getByTestId(`approval-row-${c.caseId}`)).toHaveCount(0);

    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${c.caseId}`)).state).toBe("CONTACTED");
    const after = await api<CaseDetail>(page, `/cases/${c.caseId}`);
    expect(after.draft?.sent_body).toBe(c.draft);

    const decided = (await auditFor(auditor.page, "communication", c.communicationId!)).find((e) => e.action === "approval_decided");
    expect(decided?.actor_type).toBe("user");
    expect(decided?.after).toMatchObject({ decision: "approved", was_edited: false, chars_changed: 0 });
    expect(sql(`select count(*) from approvals where case_id = '${c.caseId}' and decision = 'approved'`)).toBe("1");
    // The real send job was queued for the worker (it will refuse: no billing contact).
    expect(sql(`select count(*) from jobs where kind = 'send_email' and payload->>'case_id' = '${c.caseId}'`)).toBe("1");

    await page.goto(`/communications?case_id=${c.caseId}`);
    await expect(page.getByTestId(`thread-item-${c.communicationId}`)).toContainText("Please remit.");
    await expect(page.getByTestId(`edited-${c.communicationId}`)).toHaveCount(0);
    await page.goto(`/cases/${c.caseId}`);
    await expect(page.getByTestId("detail-state")).toHaveText("CONTACTED");
    await expect(page.getByRole("heading", { name: "Sent email" })).toBeVisible();
  });

  test("edit then send: the sent text carries the edit, the diff is recorded, and the thread marks it edited", async () => {
    const { page } = s;
    const c = awaitingCase();
    await page.goto(`/approvals?case=${c.caseId}`);
    const editor = page.getByTestId("draft-editor");
    const marker = `E2E-EDIT-${Date.now()}`;
    await editor.fill(`${c.draft}\n${marker}\n`);
    await expect(page.getByText("· edited")).toBeVisible();
    await page.getByTestId("send-button").click();
    await expect(page.getByTestId(`approval-row-${c.caseId}`)).toHaveCount(0);

    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${c.caseId}`)).state).toBe("CONTACTED");
    const after = await api<CaseDetail>(page, `/cases/${c.caseId}`);
    expect(after.draft?.sent_body).toContain(marker);
    expect(after.draft?.sent_body).not.toBe(after.draft?.draft_body);
    const decided = (await auditFor(auditor.page, "communication", c.communicationId!)).find((e) => e.action === "approval_decided");
    expect(decided?.after).toMatchObject({ decision: "approved", was_edited: true });
    expect(Number(decided?.after?.chars_changed)).toBeGreaterThanOrEqual(marker.length);

    await page.goto(`/communications?case_id=${c.caseId}`);
    await expect(page.getByTestId(`edited-${c.communicationId}`)).toBeVisible();
    await expect(page.getByTestId(`body-${c.communicationId}`)).toContainText(marker);
  });

  test("half flow: an edit that is never sent is not saved; coming back shows the original draft", async () => {
    const { page } = s;
    const c = awaitingCase();
    await page.goto(`/approvals?case=${c.caseId}`);
    await page.getByTestId("draft-editor").fill("a change the user walks away from");
    await page.getByRole("link", { name: "Open case" }).click();
    await page.waitForURL(new RegExp(`/cases/${c.caseId}$`));
    await expect(page.getByTestId("detail-state")).toHaveText("AWAITING_APPROVAL");
    await expect(page.getByTestId("detail-draft")).toContainText("Please remit.");

    const detail = await api<CaseDetail>(page, `/cases/${c.caseId}`);
    expect(detail.draft?.draft_body).toBe(c.draft);
    expect(detail.draft?.sent_body).toBeNull();

    await page.goto(`/approvals?case=${c.caseId}`);
    await expect(page.getByTestId("draft-editor")).toHaveValue(c.draft);
    await expect(page.getByText("· edited")).toHaveCount(0);
  });

  test("fact guard: a value that is not one of the case's facts is flagged before send; the real ones show as used", async () => {
    const { page } = s;
    const c = awaitingCase();
    await page.goto(`/approvals?case=${c.caseId}`);
    // The seeded draft names the invoice and nothing else, all of it grounded.
    await expect(page.getByTestId("draft-warning")).toHaveCount(0);
    await expect(page.locator('[data-fact="number"]')).toHaveAttribute("data-used", "true");
    await expect(page.locator('[data-fact="amount"]')).toHaveAttribute("data-used", "false");

    const editor = page.getByTestId("draft-editor");
    await editor.fill(`${c.draft}\nThe balance is ${usd(25_000)}, plus a $99.00 late fee.`);
    await expect(page.locator('[data-fact="amount"]')).toHaveAttribute("data-used", "true");
    const warning = page.getByTestId("draft-warning");
    await expect(warning).toContainText("1 value is not in this case's facts");
    await expect(warning).toContainText("$99.00");
    await expect(warning).not.toContainText(usd(25_000));
    await expect(page.getByTestId("send-button")).toContainText("Send anyway");

    await editor.fill(c.draft);
    await expect(page.getByTestId("draft-warning")).toHaveCount(0);
    await expect(page.getByTestId("send-button")).not.toContainText("anyway");
  });

  test("keyboard: J/K walk the queue, E edits the draft, R goes to the reject reason", async () => {
    const { page } = s;
    const a = awaitingCase();
    awaitingCase(); // a queue of at least two
    await page.goto(`/approvals?case=${a.caseId}`);
    await expect(page.getByTestId(`approval-row-${a.caseId}`)).toHaveAttribute("aria-current", "true");
    const ids = (await api<Queue>(page, "/cases?state=AWAITING_APPROVAL")).items.map((i) => i.id);
    const next = ids[(ids.indexOf(a.caseId) + 1) % ids.length];

    await page.keyboard.press("j");
    await expect(page.getByTestId(`approval-row-${next}`)).toHaveAttribute("aria-current", "true");
    await page.keyboard.press("k");
    await expect(page.getByTestId(`approval-row-${a.caseId}`)).toHaveAttribute("aria-current", "true");
    await page.keyboard.press("e");
    await expect(page.getByTestId("draft-editor")).toBeFocused();
    await page.keyboard.press("Escape");
    await page.keyboard.press("r");
    await expect(page.getByTestId("reject-reason")).toBeFocused();
  });

  test("guards: an empty draft cannot be sent and a reject needs a reason before the button enables", async () => {
    const { page } = s;
    const c = awaitingCase();
    await page.goto(`/approvals?case=${c.caseId}`);
    await expect(page.getByTestId("send-button")).toBeEnabled();
    await page.getByTestId("draft-editor").fill("   ");
    await expect(page.getByTestId("send-button")).toBeDisabled();
    await page.getByTestId("draft-editor").fill(c.draft);
    await expect(page.getByTestId("send-button")).toBeEnabled();

    await expect(page.getByTestId("reject-button")).toBeDisabled();
    await page.getByTestId("reject-reason").fill("   ");
    await expect(page.getByTestId("reject-button")).toBeDisabled();
    await page.getByTestId("reject-reason").fill("needs the PO number");
    await expect(page.getByTestId("reject-button")).toBeEnabled();

    // The API enforces the same rules without the UI.
    expect((await apiRequest(page, "POST", `/cases/${c.caseId}/approve-send`, { edited_draft: "   " })).status()).toBe(422);
    expect((await apiRequest(page, "POST", `/cases/${c.caseId}/reject-draft`, { reason: "  " })).status()).toBe(422);
    expect((await api<CaseDetail>(page, `/cases/${c.caseId}`)).state).toBe("AWAITING_APPROVAL");
  });

  test("reject with a reason: the case goes back to DIAGNOSING, the reason is stored and shown on the case and the thread", async () => {
    const { page } = s;
    const c = awaitingCase();
    await page.goto(`/approvals?case=${c.caseId}`);
    const reason = `E2E reject ${Date.now()}: tone`;
    await page.getByTestId("reject-reason").fill(reason);
    await page.getByTestId("reject-button").click();
    await expect(page.getByTestId(`approval-row-${c.caseId}`)).toHaveCount(0);

    await expect
      .poll(async () => (await auditFor(auditor.page, "collection_case", c.caseId)).some((e) => e.after?.event === "RETRY"))
      .toBe(true);
    const detail = await api<CaseDetail>(page, `/cases/${c.caseId}`);
    expect(detail.draft?.reject_reason).toBe(reason);
    const decided = (await auditFor(auditor.page, "communication", c.communicationId!)).find((e) => e.action === "approval_decided");
    expect(decided?.after).toMatchObject({ decision: "rejected", reason });
    // A fresh diagnosis was queued for the worker.
    expect(sql(`select count(*) from jobs where kind = 'diagnose_case' and payload->>'case_id' = '${c.caseId}'`)).toBe("1");

    await page.goto(`/cases/${c.caseId}`);
    await expect(page.getByText(`Rejected: ${reason}`)).toBeVisible();
    await page.goto(`/communications?case_id=${c.caseId}`);
    await expect(page.getByTestId(`thread-item-${c.communicationId}`)).toContainText(`Rejected: ${reason}`);
  });

  test("stale screen: sending a case someone else already decided shows the API's 409 verbatim", async () => {
    const { page } = s;
    const c = awaitingCase();
    await page.goto(`/approvals?case=${c.caseId}`);
    await expect(page.getByTestId("draft-editor")).toHaveValue(c.draft);
    // A colleague approves it first, straight through the API.
    await apiPost(page, `/cases/${c.caseId}/approve-send`, {}, { "Idempotency-Key": crypto.randomUUID() });

    await page.getByTestId("send-button").click();
    const error = page.getByTestId("approval-error");
    await expect(error).toContainText("409");
    await expect(error).toContainText("invalid_state");
    // The stale editor is still there; a reload shows the truth.
    await page.reload();
    await expect(page.getByTestId(`approval-row-${c.caseId}`)).toHaveCount(0);
  });

  test("double submit: the same Idempotency-Key replays the first decision instead of acting twice", async () => {
    const { page } = s;
    const c = awaitingCase();
    const key = crypto.randomUUID();
    const first = await apiPost<Record<string, unknown>>(page, `/cases/${c.caseId}/approve-send`, { edited_draft: `${c.draft} edited` }, { "Idempotency-Key": key });
    const replay = await apiPost<Record<string, unknown>>(page, `/cases/${c.caseId}/approve-send`, { edited_draft: `${c.draft} edited` }, { "Idempotency-Key": key });
    expect(replay).toEqual(first);
    expect(first).toMatchObject({ decision: "approved", was_edited: true, state: "CONTACTED" });
    expect(sql(`select count(*) from approvals where case_id = '${c.caseId}'`)).toBe("1");
    expect(sql(`select count(*) from jobs where kind = 'send_email' and payload->>'case_id' = '${c.caseId}'`)).toBe("1");
    // A different key on an already-sent case is the real 409.
    const again = await apiRequest(page, "POST", `/cases/${c.caseId}/approve-send`, {}, { "Idempotency-Key": crypto.randomUUID() });
    expect(again.status()).toBe(409);
    expect(await again.json()).toMatchObject({ detail: { code: "invalid_state", state: "CONTACTED" } });
  });

  test("a case awaiting approval with no draft cannot be sent (409 no_draft); the screen says so", async () => {
    const { page } = s;
    const c = awaitingCase({ withDraft: false });
    const res = await apiRequest(page, "POST", `/cases/${c.caseId}/approve-send`, {});
    expect(res.status()).toBe(409);
    expect(await res.json()).toMatchObject({ detail: { code: "no_draft" } });
    await page.goto(`/approvals?case=${c.caseId}`);
    await expect(page.getByText("This case has no draft to review.")).toBeVisible();
  });

  test("after a decision the editor moves on to the next waiting case", async () => {
    const { page } = s;
    const first = awaitingCase();
    const second = awaitingCase();
    await page.goto(`/approvals?case=${first.caseId}`);
    await page.getByTestId("send-button").click();
    await expect(page.getByTestId(`approval-row-${first.caseId}`)).toHaveCount(0);
    // Whatever the queue holds next is selected — never the case just decided.
    await expect(page.locator("[data-testid^=approval-row-][aria-current=true]")).toHaveCount(1);
    await expect(page.getByTestId(`approval-row-${second.caseId}`)).toBeVisible();
    expect((await api<CaseDetail>(page, `/cases/${second.caseId}`)).state).toBe("AWAITING_APPROVAL");
  });
});
