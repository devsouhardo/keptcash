import { expect, test } from "../helpers/test";
import { api, auditFor, isoDate, signedIn, usd, type CaseDetail, type Signed } from "../helpers/api";
import { sql } from "../helpers/db";
import { Seed } from "../helpers/seed";

/**
 * The engine loop, driven through the REAL worker (`backend/app/worker.py`,
 * polling every 5s): each test seeds the rows a job needs, queues that job
 * exactly the way the scheduler does (a `jobs` row), and asserts the outcome
 * through the API, the audit trail and the screens. No LLM is on the path of
 * anything asserted here — these are the deterministic halves of the loop:
 * case opening, rule-based diagnosis, promise recording/watching, cadence
 * boundaries, exact payment matching and $ recovered attribution.
 *
 * The recurring jobs run on their own too (open_cases 10 min, watch_promises
 * daily, run_cadence hourly, match_payments 5 min); queueing one on demand is
 * the same code path, just now.
 */

const JOB_MS = 120_000; // the worker runs one job per tenant per 5s pass; other due jobs queue ahead
// 500ms, not 2s: these all wait on the worker's 5s pass, so the sampling
// interval is pure detection lag on top of it. Same predicate, same timeout.
const POLL = { timeout: JOB_MS, intervals: [500] };

let s: Signed;
let seed: Seed;

type Transition = { before: string; event: string; after: string; actor: string };
async function transitions(caseId: string): Promise<Transition[]> {
  return (await auditFor(s.page, "collection_case", caseId))
    .filter((e) => e.action === "case_transition")
    .map((e) => ({
      before: String(e.before?.state),
      event: String(e.after?.event),
      after: String(e.after?.state),
      actor: e.actor_type,
    }));
}

test.describe.configure({ mode: "serial" });

test.describe("engine loop through the real worker", () => {
  test.beforeAll(async ({ browser }) => {
    s = await signedIn(browser, "manager");
    seed = new Seed(s.tenantId);
  });
  test.afterAll(async () => {
    seed.cleanup();
    await s.context.close();
  });

  test("open_cases: an overdue invoice becomes a NEW → DIAGNOSING case; the missing-PO rule diagnoses it with evidence; a disputing customer is skipped", async () => {
    test.setTimeout(JOB_MS * 3);
    const { page } = s;
    const customer = seed.customer();
    const invoice = seed.invoice(customer.id, { amountCents: 44_000, dueDaysAgo: 10, poReference: null });
    const tooFresh = seed.invoice(customer.id, { amountCents: 1_000, dueDaysAgo: 1 }); // inside min_days_overdue
    // Dirty-data guard: a customer already disputing gets no fresh chase.
    const disputing = seed.customer();
    const disputedInvoice = seed.invoice(disputing.id, { amountCents: 9_000, dueDaysAgo: 40 });
    seed.dispute(seed.case(disputedInvoice.id, { state: "DISPUTED" }), "short shipment");
    const skipped = seed.invoice(disputing.id, { amountCents: 8_000, dueDaysAgo: 12 });

    const jobId = seed.job("open_cases");
    let caseId = "";
    await expect
      .poll(async () => {
        const { items } = await api<{ items: CaseDetail[] }>(page, "/cases?state=DIAGNOSING&limit=500");
        const mine = items.find((c) => c.invoice.id === invoice.id);
        if (mine) caseId = mine.id;
        return mine?.state ?? null;
      }, { ...POLL, message: "waiting for open_cases to open the seeded invoice's case" })
      .toBe("DIAGNOSING");
    expect(seed.jobStatus(jobId).status).toBe("done");
    expect(sql(`select count(*) from collection_cases where invoice_id in ('${tooFresh.id}', '${skipped.id}')`)).toBe("0");
    // The skip is recorded on the QBO integration's sync health, so only a tenant with QBO connected shows it.
    const health = (await api<{ items: Array<{ provider: string; sync_health: { open_cases_skipped?: Array<{ invoice_id: string; reason: string }> } }> }>(page, "/integrations")).items.find((i) => i.provider === "qbo");
    if (health) {
      expect(health.sync_health.open_cases_skipped).toEqual(expect.arrayContaining([{ invoice_id: skipped.id, reason: "customer has an open dispute" }]));
    }

    const opened = await auditFor(page, "collection_case", caseId);
    expect(opened.map((e) => e.action).slice(0, 2)).toEqual(["case_opened", "case_transition"]);
    expect(opened[0].actor_type).toBe("system");
    expect(opened[1].after).toMatchObject({ state: "DIAGNOSING", event: "DIAGNOSED" });

    // diagnose_case was queued by the opener and runs next: no PO → missing_po, rule-based, no LLM.
    await expect
      .poll(async () => (await api<CaseDetail>(page, `/cases/${caseId}`)).blocker_type, { ...POLL, message: "waiting for diagnose_case" })
      .toBe("missing_po");
    const detail = await api<CaseDetail>(page, `/cases/${caseId}`);
    expect(detail.blocker_confidence).toBeCloseTo(0.9, 5);
    expect(detail.evidence).toEqual([{ entity: "invoice", id: invoice.id, field: "po_reference", note: "invoice carries no PO reference" }]);
    const diagnosed = (await auditFor(page, "collection_case", caseId)).find((e) => e.action === "case_diagnosed");
    expect(diagnosed?.actor_type).toBe("system");
    expect(diagnosed?.after).toMatchObject({ blocker_type: "missing_po", method: "rule" });
    expect(sql(`select method, score > 0 from risk_scores where case_id = '${caseId}'`)).toBe("heuristic|t");
    // The draft job was handed on (it needs the LLM; not asserted here).
    expect(sql(`select count(*) from jobs where kind = 'draft_email' and payload->>'case_id' = '${caseId}'`)).toBe("1");

    await page.goto(`/cases/${caseId}`);
    await expect(page.getByTestId("detail-blocker")).toHaveText("missing_po");
    await expect(page.getByTestId("detail-confidence")).toHaveText("0.90");
    await expect(page.getByTestId("evidence-0")).toContainText("invoice carries no PO reference");
    await expect(page.getByTestId("evidence-0").getByRole("link")).toHaveAttribute("href", `/invoices/${invoice.id}`);
    await page.goto(`/invoices/${invoice.id}`);
    await expect(page.getByText("missing_po")).toBeVisible();
  });

  test("record_promise: a valid extracted promise is stored and the case waits; an invalid one escalates to a human with the reason", async () => {
    test.setTimeout(JOB_MS * 3);
    const { page } = s;
    const customer = seed.customer();
    const mk = (state: "CONTACTED" | "PROMISE_TO_PAY" = "CONTACTED") => {
      const invoice = seed.invoice(customer.id, { amountCents: 20_000, dueDaysAgo: 20 });
      const caseId = seed.case(invoice.id, { state });
      const inbound = seed.communication(caseId, { direction: "inbound", sentBody: "we will pay", occurredDaysAgo: 0 });
      return { caseId, inbound };
    };
    const good = mk();
    const past = mk();
    const tooFar = mk();
    const tooMuch = mk();
    const promisedDate = isoDate(7);
    seed.job("record_promise", { case_id: good.caseId, communication_id: good.inbound, promised_date: promisedDate, promised_amount_cents: 20_000 });
    seed.job("record_promise", { case_id: past.caseId, communication_id: past.inbound, promised_date: isoDate(-1) });
    seed.job("record_promise", { case_id: tooFar.caseId, communication_id: tooFar.inbound, promised_date: isoDate(120) });
    seed.job("record_promise", { case_id: tooMuch.caseId, communication_id: tooMuch.inbound, promised_date: promisedDate, promised_amount_cents: 99_999 });

    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${good.caseId}`)).state, POLL).toBe("PROMISE_TO_PAY");
    expect(sql(`select amount_cents, promised_date, status from promises_to_pay where case_id = '${good.caseId}'`)).toBe(`20000|${promisedDate}|open`);
    expect(await transitions(good.caseId)).toEqual([{ before: "CONTACTED", event: "REPLY_PROMISE", after: "PROMISE_TO_PAY", actor: "system" }]);
    const recorded = (await api<{ items: Array<{ action: string; after: Record<string, unknown> | null }> }>(page, "/audit?entity_type=promise_to_pay&limit=100")).items.find(
      (e) => e.action === "promise_recorded" && e.after?.case_id === good.caseId,
    );
    expect(recorded?.after).toMatchObject({ amount_cents: 20_000, promised_date: promisedDate });

    for (const [c, reason] of [
      [past, "promise_date_not_in_future"],
      [tooFar, "promise_date_too_far_out"],
      [tooMuch, "promise_amount_exceeds_balance"],
    ] as const) {
      await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${c.caseId}`)).state, POLL).toBe("HUMAN_REVIEW");
      const rejected = (await auditFor(page, "communication", c.inbound)).find((e) => e.action === "promise_rejected");
      expect(rejected?.after).toMatchObject({ case_id: c.caseId, reason });
      expect(sql(`select count(*) from promises_to_pay where case_id = '${c.caseId}'`)).toBe("0");
    }
    await page.goto(`/cases/${good.caseId}`);
    await expect(page.getByTestId("detail-state")).toHaveText("PROMISE_TO_PAY");
    await page.goto("/cases?state=HUMAN_REVIEW");
    await expect(page.getByTestId(`case-row-${past.caseId}`)).toContainText("Take over");
  });

  test("watch_promises: a promise past its date breaks; the first break retries diagnosis, the second hands the case to a human", async () => {
    test.setTimeout(JOB_MS * 2);
    const { page } = s;
    const customer = seed.customer();
    const mk = (breakCount: number) => {
      const invoice = seed.invoice(customer.id, { amountCents: 15_000, dueDaysAgo: 30, poReference: "PO-2" });
      const caseId = seed.case(invoice.id, { state: "PROMISE_TO_PAY", breakCount });
      const inbound = seed.communication(caseId, { direction: "inbound", sentBody: "promise", occurredDaysAgo: 5 });
      const promiseId = seed.promise(caseId, { amountCents: 15_000, promisedDate: isoDate(-1), sourceCommunicationId: inbound });
      return { caseId, promiseId };
    };
    const first = mk(0);
    const second = mk(1);
    const future = mk(0);
    sql(`update promises_to_pay set promised_date = '${isoDate(5)}' where id = '${future.promiseId}'`);

    seed.job("watch_promises");
    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${second.caseId}`)).state, POLL).toBe("HUMAN_REVIEW");
    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${first.caseId}`)).break_count, POLL).toBe(1);

    expect(await transitions(first.caseId)).toEqual([
      { before: "PROMISE_TO_PAY", event: "PROMISE_BROKEN", after: "BROKEN", actor: "system" },
      { before: "BROKEN", event: "RETRY", after: "DIAGNOSING", actor: "system" },
    ]);
    expect(sql(`select status from promises_to_pay where id = '${first.promiseId}'`)).toBe("broken");
    expect(sql(`select count(*) from jobs where kind = 'diagnose_case' and payload->>'case_id' = '${first.caseId}'`)).toBe("1");

    expect(await transitions(second.caseId)).toEqual([
      { before: "PROMISE_TO_PAY", event: "PROMISE_BROKEN", after: "BROKEN", actor: "system" },
      { before: "BROKEN", event: "ESCALATE", after: "HUMAN_REVIEW", actor: "system" },
    ]);
    expect((await api<CaseDetail>(page, `/cases/${second.caseId}`)).break_count).toBe(2);
    const counted = (await auditFor(page, "collection_case", second.caseId)).find((e) => e.action === "break_count_incremented");
    expect(counted?.before).toEqual({ break_count: 1 });
    expect(counted?.after).toEqual({ break_count: 2 });

    // A promise still in the future is untouched.
    expect((await api<CaseDetail>(page, `/cases/${future.caseId}`)).state).toBe("PROMISE_TO_PAY");
    expect(sql(`select status from promises_to_pay where id = '${future.promiseId}'`)).toBe("open");

    await page.goto(`/cases/${second.caseId}`);
    await expect(page.getByTestId("detail-state")).toHaveText("HUMAN_REVIEW");
    await expect(page.locator('dl[aria-label="Case fields"] div', { hasText: "Broken promises" }).locator("dd")).toHaveText("2");
  });

  test("run_cadence: day-7 follow-up re-diagnoses a silent case, day-45 hands it to a human, a case with a reply is left alone", async () => {
    test.setTimeout(JOB_MS * 2);
    const { page } = s;
    const customer = seed.customer();
    const mk = (sentDaysAgo: number, replied = false) => {
      const invoice = seed.invoice(customer.id, { amountCents: 12_000, dueDaysAgo: sentDaysAgo + 5, poReference: "PO-3" });
      const caseId = seed.case(invoice.id, { state: "CONTACTED", blockerType: "forgetfulness", blockerConfidence: 0.8 });
      seed.communication(caseId, { direction: "outbound", draftBody: "Subject: s\n\nd", sentBody: "Subject: s\n\nsent", occurredDaysAgo: sentDaysAgo });
      if (replied) seed.communication(caseId, { direction: "inbound", sentBody: "got it", occurredDaysAgo: Math.max(sentDaysAgo - 1, 0) });
      return caseId;
    };
    const followup = mk(8);
    const humanReview = mk(46);
    const replied = mk(8, true);

    seed.job("run_cadence");
    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${humanReview}`)).state, POLL).toBe("HUMAN_REVIEW");
    await expect.poll(async () => (await transitions(followup)).map((t) => t.event), POLL).toContain("RETRY");

    const actions = (caseId: string) =>
      sql(`select action_type || ':' || status from collection_actions where case_id = '${caseId}' order by scheduled_for`).split("\n");
    expect(actions(followup)).toEqual([
      "first:executed",
      "followup:executed",
      "firmer:scheduled",
      "escalation_contact:scheduled",
      "manager_flag:scheduled",
      "human_review:scheduled",
    ]);
    expect(sql(`select count(*) from jobs where kind = 'diagnose_case' and payload->>'case_id' = '${followup}'`)).toBe("1");

    expect(actions(humanReview)).toEqual([
      "first:executed",
      "followup:suspended",
      "firmer:suspended",
      "escalation_contact:suspended",
      "manager_flag:suspended",
      "human_review:executed",
    ]);
    expect(await transitions(humanReview)).toEqual([{ before: "CONTACTED", event: "ESCALATE", after: "HUMAN_REVIEW", actor: "system" }]);

    expect((await api<CaseDetail>(page, `/cases/${replied}`)).state).toBe("CONTACTED");
    expect(sql(`select count(*) from collection_actions where case_id = '${replied}'`)).toBe("0");
  });

  test("match_payments: QBO's own linkage settles the invoice, keeps the promise, closes the case and attributes $ recovered; an exact amount closes an unchased case for $0; an ambiguous one waits", async () => {
    test.setTimeout(JOB_MS * 2);
    const { page, userId } = s;
    const customer = seed.customer();
    // (a) Linked in QBO: chased by a human three days ago, promised, now paid in full.
    const linked = seed.invoice(customer.id, { amountCents: 33_000, dueDaysAgo: 25, qboId: `qbo-${seed.tag()}` });
    const linkedCase = seed.case(linked.id, { state: "PROMISE_TO_PAY", blockerType: "forgetfulness", blockerConfidence: 0.8 });
    const sent = seed.communication(linkedCase, { direction: "outbound", draftBody: "Subject: s\n\nd", sentBody: "Subject: s\n\nsent", occurredDaysAgo: 3 });
    seed.approval(linkedCase, sent, { decidedBy: userId, decidedDaysAgo: 3 });
    const reply = seed.communication(linkedCase, { direction: "inbound", sentBody: "paying", classification: "PAYMENT_SCHEDULED", confidence: 0.9, occurredDaysAgo: 2 });
    const promiseId = seed.promise(linkedCase, { amountCents: 33_000, promisedDate: isoDate(2), sourceCommunicationId: reply });
    const linkedQboId = sql(`select qbo_id from invoices where id = '${linked.id}'`);
    const linkedPayment = seed.payment({
      customerId: customer.id,
      amountCents: 33_000,
      receivedDate: isoDate(0),
      payload: { LinkedTxn: [{ TxnType: "Invoice", TxnId: linkedQboId }] },
    });
    // (b) No linkage, but exactly one open invoice of that customer has this balance.
    const exactCustomer = seed.customer();
    const exact = seed.invoice(exactCustomer.id, { amountCents: 4_321, dueDaysAgo: 10 });
    const exactCase = seed.case(exact.id, { state: "NEW" });
    const exactPayment = seed.payment({ customerId: exactCustomer.id, amountCents: 4_321, receivedDate: isoDate(0) });
    // (c) Two invoices with the same balance: a human decides.
    const ambiguousCustomer = seed.customer();
    seed.invoice(ambiguousCustomer.id, { amountCents: 777, dueDaysAgo: 10 });
    seed.invoice(ambiguousCustomer.id, { amountCents: 777, dueDaysAgo: 11 });
    const ambiguousPayment = seed.payment({ customerId: ambiguousCustomer.id, amountCents: 777, receivedDate: isoDate(0) });

    const before = await api<{ recovered_cents: number }>(page, "/dashboard");
    seed.job("match_payments");
    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${linkedCase}`)).state, POLL).toBe("CLOSED");
    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${exactCase}`)).state, POLL).toBe("CLOSED");

    expect((await api<CaseDetail>(page, `/cases/${linkedCase}`)).invoice.balance_cents).toBe(0);
    expect(sql(`select matched_by from payments where id = '${linkedPayment}'`)).toBe("exact");
    expect(sql(`select status from promises_to_pay where id = '${promiseId}'`)).toBe("kept");
    const trail = await auditFor(page, "collection_case", linkedCase);
    expect(trail.find((e) => e.action === "recovery_attributed")?.after).toMatchObject({ recovered_cents: 33_000, payment_id: linkedPayment, invoice_id: linked.id });
    expect(await transitions(linkedCase)).toEqual([{ before: "PROMISE_TO_PAY", event: "PAID", after: "CLOSED", actor: "system" }]);
    expect((await auditFor(page, "promise_to_pay", promiseId)).find((e) => e.action === "promise_kept")?.after).toMatchObject({ status: "kept" });

    expect(sql(`select matched_by, matched_invoice_id from payments where id = '${exactPayment}'`)).toBe(`exact|${exact.id}`);
    expect((await auditFor(page, "collection_case", exactCase)).find((e) => e.action === "recovery_attributed")?.after).toMatchObject({ recovered_cents: 0 });
    expect(sql(`select matched_invoice_id is null from payments where id = '${ambiguousPayment}'`)).toBe("t");

    const after = await api<{ recovered_cents: number }>(page, "/dashboard");
    expect(after.recovered_cents - before.recovered_cents).toBeGreaterThanOrEqual(33_000);

    await page.goto("/payments");
    await expect(page.getByTestId(`matched-row-${linkedPayment}`)).toContainText("exact");
    await expect(page.getByTestId(`matched-row-${linkedPayment}`)).toContainText(usd(33_000));
    await expect(page.getByTestId(`payment-row-${ambiguousPayment}`)).toBeVisible();
    await page.goto("/");
    await expect(page.getByTestId("kpi-recovered")).toHaveText(usd(after.recovered_cents));
    await page.goto("/analytics");
    await expect(page.getByTestId("recovered-total")).toHaveText(usd((await api<{ recovered_cents: number }>(page, "/analytics")).recovered_cents));
  });

  test("a job that cannot run is retried, then failed and audited — never a crashed worker", async () => {
    test.setTimeout(JOB_MS);
    const { page } = s;
    const jobId = seed.job("no_such_handler", { note: seed.stamp });
    await expect.poll(() => seed.jobStatus(jobId).status, POLL).toBe("failed");
    expect(seed.jobStatus(jobId).last_error).toContain("no handler registered");
    expect(sql(`select attempts from jobs where id = '${jobId}'`)).toBe("3");
    const failed = (await auditFor(page, "job", jobId)).find((e) => e.action === "job_failed");
    expect(failed?.actor_type).toBe("system");
    expect(failed?.after).toMatchObject({ status: "failed", attempts: 3 });
    // The worker is still alive: it keeps serving jobs after the failure.
    const probe = seed.job("no_such_handler");
    await expect.poll(() => seed.jobStatus(probe).status, POLL).toBe("failed");
    sql(`delete from jobs where id in ('${jobId}', '${probe}')`);
  });
});
