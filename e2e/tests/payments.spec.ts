import { expect, test } from "../helpers/test";
import { api, apiPost, apiRequest, auditFor, isoDate, signedIn, usd, type CaseDetail, type Signed } from "../helpers/api";
import { sql } from "../helpers/db";
import { Seed } from "../helpers/seed";

/**
 * Payments screen (#59/#63): the unmatched queue with candidates inline, a
 * manual match through the UI (full, partial, wrong), the matched history,
 * and the $ recovered attribution rule when a human match settles a case
 * that was chased before the money arrived.
 */

type Candidate = { id: string; number: string; balance_cents: number };
type Unmatched = { id: string; amount_cents: number; customer: { id: string; name: string } | null; candidates: Candidate[] };
type Dashboard = { recovered_cents: number };

let s: Signed;
let auditor: Signed; // audit reads are manager+
let seed: Seed;

/** One customer, one open invoice (with a case) per balance, one unmatched payment. */
function queueEntry(balances: number[], amountCents: number, state: "NEW" | "CONTACTED" = "NEW") {
  const customer = seed.customer();
  const invoices = balances.map((balance) => {
    const invoice = seed.invoice(customer.id, { amountCents: balance, dueDaysAgo: 30 });
    const caseId = seed.case(invoice.id, { state, blockerType: "forgetfulness", blockerConfidence: 0.8 });
    return { ...invoice, caseId };
  });
  const paymentId = seed.payment({ customerId: customer.id, amountCents, receivedDate: isoDate(0) });
  return { customer, invoices, paymentId };
}

test.describe("payments", () => {
  test.beforeAll(async ({ browser }) => {
    s = await signedIn(browser, "staff");
    auditor = await signedIn(browser, "manager");
    seed = new Seed(s.tenantId);
  });
  test.afterAll(async () => {
    seed.cleanup();
    await s.context.close();
    await auditor.context.close();
  });

  test("an ambiguous payment lists its candidates; picking one settles that invoice, closes its case and leaves the other alone", async () => {
    const { page } = s;
    // Two open invoices with the same balance: the exact matcher must leave this one for a human.
    const q = queueEntry([12_345, 12_345], 12_345);
    const [target, other] = q.invoices;

    await page.goto("/payments");
    await expect(page.getByRole("heading", { name: "Payments" })).toBeVisible();
    const row = page.getByTestId(`payment-row-${q.paymentId}`);
    await expect(row).toContainText(q.customer.name);
    await expect(row).toContainText(usd(12_345));

    const mine = (await api<{ items: Unmatched[] }>(page, "/payments/unmatched")).items.find((p) => p.id === q.paymentId);
    expect(mine?.candidates.map((c) => c.id).sort()).toEqual([target.id, other.id].sort());
    for (const c of mine!.candidates) {
      const button = page.getByTestId(`candidate-${q.paymentId}-${c.id}`);
      await expect(button).toContainText(c.number);
      await expect(button).toContainText(usd(c.balance_cents));
    }

    await page.getByTestId(`candidate-${q.paymentId}-${target.id}`).click();
    await expect(row).toHaveCount(0);
    const history = page.getByTestId(`matched-row-${q.paymentId}`);
    await expect(history).toContainText(target.number);
    await expect(history).toContainText("human");
    await expect(history).toContainText(q.customer.name);

    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${target.caseId}`)).state).toBe("CLOSED");
    expect((await api<CaseDetail>(page, `/cases/${target.caseId}`)).invoice.balance_cents).toBe(0);
    const untouched = await api<CaseDetail>(page, `/cases/${other.caseId}`);
    expect(untouched.state).toBe("NEW");
    expect(untouched.invoice.balance_cents).toBe(12_345);
    const matched = (await auditFor(auditor.page, "payment", q.paymentId)).find((e) => e.action === "payment_matched");
    expect(matched?.actor_type).toBe("user");
    expect(matched?.after).toMatchObject({ matched_by: "human", amount_cents: 12_345, balance_cents: 0 });
    // Never chased, so nothing is attributed to the AI.
    expect((await auditFor(auditor.page, "collection_case", target.caseId)).find((e) => e.action === "recovery_attributed")?.after).toMatchObject({ recovered_cents: 0 });

    // The history row links to the invoice, which now reads as settled.
    await history.getByRole("link", { name: target.number }).click();
    await page.waitForURL(new RegExp(`/invoices/${target.id}$`));
    await expect(page.getByTestId("detail-days-overdue")).toHaveText("Settled");
  });

  test("a partial payment reduces the balance and leaves the case open", async () => {
    const { page } = s;
    const q = queueEntry([12_345], 5_000);
    const [target] = q.invoices;
    await page.goto("/payments");
    await page.getByTestId(`candidate-${q.paymentId}-${target.id}`).click();
    await expect(page.getByTestId(`payment-row-${q.paymentId}`)).toHaveCount(0);
    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${target.caseId}`)).invoice.balance_cents).toBe(7_345);
    expect((await api<CaseDetail>(page, `/cases/${target.caseId}`)).state).toBe("NEW");
  });

  test("$ recovered: a human match that settles a case chased before the money arrived attributes the amount and keeps the promise", async () => {
    const { page, userId } = s;
    const q = queueEntry([30_000, 30_000], 30_000, "CONTACTED");
    const [target] = q.invoices;
    // The AI drafted, a human approved and sent three days ago; the customer promised to pay.
    const comm = seed.communication(target.caseId, { direction: "outbound", draftBody: "Subject: s\n\nd", sentBody: "Subject: s\n\nsent", occurredDaysAgo: 3 });
    seed.approval(target.caseId, comm, { decidedBy: userId, decidedDaysAgo: 3 });
    const inbound = seed.communication(target.caseId, { direction: "inbound", sentBody: "will pay", classification: "PAYMENT_SCHEDULED", confidence: 0.9, occurredDaysAgo: 2 });
    const promiseId = seed.promise(target.caseId, { amountCents: 30_000, promisedDate: isoDate(3), sourceCommunicationId: inbound });

    const before = await api<Dashboard>(page, "/dashboard");
    await page.goto("/payments");
    await page.getByTestId(`candidate-${q.paymentId}-${target.id}`).click();
    await expect(page.getByTestId(`matched-row-${q.paymentId}`)).toBeVisible();

    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${target.caseId}`)).state).toBe("CLOSED");
    const attributed = (await auditFor(auditor.page, "collection_case", target.caseId)).find((e) => e.action === "recovery_attributed");
    expect(attributed?.after).toMatchObject({ recovered_cents: 30_000, payment_id: q.paymentId });
    const kept = (await auditFor(auditor.page, "promise_to_pay", promiseId)).find((e) => e.action === "promise_kept");
    expect(kept?.after).toMatchObject({ status: "kept" });
    expect(sql(`select status from promises_to_pay where id = '${promiseId}'`)).toBe("kept");

    const after = await api<Dashboard>(page, "/dashboard");
    expect(after.recovered_cents - before.recovered_cents).toBeGreaterThanOrEqual(30_000);
    await page.goto("/");
    await expect(page.getByTestId("kpi-recovered")).toHaveText(usd(after.recovered_cents));
  });

  test("API errors surface verbatim: a stale row shows the 409, an oversized payment the 422", async () => {
    const { page } = s;
    const raced = queueEntry([12_345, 12_345], 12_345);
    const [target] = raced.invoices;
    await page.goto("/payments");
    await expect(page.getByTestId(`payment-row-${raced.paymentId}`)).toBeVisible();
    // Someone else matches it first, straight through the API.
    await apiPost(page, `/payments/${raced.paymentId}/match`, { invoice_id: target.id }, { "Idempotency-Key": crypto.randomUUID() });
    await page.getByTestId(`candidate-${raced.paymentId}-${target.id}`).click();
    const error = page.getByTestId(`match-error-${raced.paymentId}`);
    await expect(error).toContainText("409");
    await expect(error).toContainText("already_matched");
    await expect(page.getByTestId(`payment-row-${raced.paymentId}`)).toBeVisible();

    const big = queueEntry([5_000, 5_000], 7_000);
    await page.reload();
    await page.getByTestId(`candidate-${big.paymentId}-${big.invoices[0].id}`).click();
    const tooBig = page.getByTestId(`match-error-${big.paymentId}`);
    await expect(tooBig).toContainText("422");
    await expect(tooBig).toContainText("amount_exceeds_balance");
    expect((await api<CaseDetail>(page, `/cases/${big.invoices[0].caseId}`)).invoice.balance_cents).toBe(5_000);
  });

  test("a payment from an unknown customer has no candidates and says so; API edge cases answer with the right codes", async () => {
    const { page } = s;
    const orphan = seed.payment({ customerId: null, amountCents: 999, receivedDate: isoDate(-1) });
    await page.goto("/payments");
    const row = page.getByTestId(`payment-row-${orphan}`);
    await expect(row).toContainText("Unknown customer");
    await expect(row).toContainText("No open invoices");
    const mine = (await api<{ items: Unmatched[] }>(page, "/payments/unmatched")).items.find((p) => p.id === orphan);
    expect(mine?.customer).toBeNull();
    expect(mine?.candidates).toEqual([]);

    // Candidates are capped at five, nearest balance first.
    const many = seed.customer();
    for (const balance of [100, 5_000, 10_000, 9_200, 200, 300]) seed.invoice(many.id, { amountCents: balance, dueDaysAgo: 10 });
    const payment = seed.payment({ customerId: many.id, amountCents: 9_500, receivedDate: isoDate(0) });
    const entry = (await api<{ items: Unmatched[] }>(page, "/payments/unmatched")).items.find((p) => p.id === payment);
    expect(entry?.candidates.map((c) => c.balance_cents)).toEqual([9_200, 10_000, 5_000, 300, 200]);

    // Matching against a settled invoice or an unknown payment is refused.
    const paid = seed.invoice(many.id, { amountCents: 50, balanceCents: 0, dueDaysAgo: 10 });
    const notOpen = await apiRequest(page, "POST", `/payments/${payment}/match`, { invoice_id: paid.id });
    expect(notOpen.status()).toBe(409);
    expect(await notOpen.json()).toMatchObject({ detail: { code: "invoice_not_open" } });
    expect((await apiRequest(page, "POST", "/payments/00000000-0000-4000-8000-000000000000/match", { invoice_id: paid.id })).status()).toBe(404);
    expect((await apiRequest(page, "POST", `/payments/${payment}/match`, { invoice_id: "00000000-0000-4000-8000-000000000000" })).status()).toBe(404);
  });
});
