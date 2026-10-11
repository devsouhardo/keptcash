import { expect, test } from "../helpers/test";
import { api, apiRequest, signedIn, usd, type CaseDetail, type Signed } from "../helpers/api";
import { Seed } from "../helpers/seed";

/**
 * Cases queue + detail (#20/#65): one seeded case per §10 state so every
 * filter tab, next-action label and detail variant is exercised on every run.
 */

type CaseItem = CaseDetail;
type CasesResponse = { items: CaseItem[]; counts: Record<string, number> };

const STATES = [
  "NEW",
  "DIAGNOSING",
  "AWAITING_APPROVAL",
  "CONTACTED",
  "PROMISE_TO_PAY",
  "BROKEN",
  "DISPUTED",
  "HUMAN_REVIEW",
  "CLOSED",
] as const;
type State = (typeof STATES)[number];

// Mirrors frontend/app/(app)/cases/format.ts NEXT_ACTION, asserted independently.
const NEXT_ACTION: Record<State, string> = {
  NEW: "Opening",
  DIAGNOSING: "Engine working",
  AWAITING_APPROVAL: "Review draft",
  CONTACTED: "Awaiting reply",
  PROMISE_TO_PAY: "Watching promise",
  BROKEN: "Promise broken",
  DISPUTED: "Resolve dispute",
  HUMAN_REVIEW: "Take over",
  CLOSED: "Closed",
};

let seed: Seed;
let s: Signed;
let customer: { id: string; name: string };
const cases: Partial<Record<State, { caseId: string; invoiceId: string; number: string }>> = {};
const REJECT_REASON = "tone too firm for a first touch";

test.describe("cases", () => {
  test.beforeAll(async ({ browser }) => {
    s = await signedIn(browser, "staff");
    seed = new Seed(s.tenantId);
    customer = seed.customer();
    for (const state of STATES) {
      const invoice = seed.invoice(customer.id, {
        amountCents: 10_000 + STATES.indexOf(state) * 1_000,
        balanceCents: state === "CLOSED" ? 0 : undefined,
        dueDaysAgo: 15 + STATES.indexOf(state),
        poReference: "PO-1",
      });
      const diagnosed = state !== "NEW";
      const caseId = seed.case(invoice.id, {
        state,
        blockerType: diagnosed ? "forgetfulness" : undefined,
        blockerConfidence: diagnosed ? 0.8 : undefined,
        evidence: diagnosed
          ? [
              { entity: "invoice", id: invoice.id, field: "due_date", note: `${15 + STATES.indexOf(state)} days overdue` },
              { entity: "customer", id: customer.id, field: "payment_history", note: "usually pays 3 days late" },
            ]
          : [],
        breakCount: state === "BROKEN" ? 1 : 0,
        recoveredCents: state === "CLOSED" ? 18_000 : 0,
        closedDaysAgo: state === "CLOSED" ? 1 : undefined,
      });
      cases[state] = { caseId, invoiceId: invoice.id, number: invoice.number };
    }
    // Draft variants the detail screen renders differently.
    seed.communication(cases.AWAITING_APPROVAL!.caseId, {
      direction: "outbound",
      draftBody: `Subject: Invoice ${cases.AWAITING_APPROVAL!.number}\n\nAwaiting your approval.`,
    });
    seed.communication(cases.CONTACTED!.caseId, {
      direction: "outbound",
      draftBody: "Subject: draft\n\nthe draft text",
      sentBody: `Subject: Invoice ${cases.CONTACTED!.number}\n\nthe SENT text`,
      occurredDaysAgo: 1,
    });
    seed.communication(cases.DIAGNOSING!.caseId, {
      direction: "outbound",
      draftBody: "Subject: rejected\n\nrejected draft",
      rejectReason: REJECT_REASON,
    });
  });

  test.afterAll(async () => {
    seed?.cleanup();
    await s?.context.close();
  });

  test("the queue lists every seeded case with the API's balance, blocker, state and next action", async () => {
    const { page } = s;
    await page.goto("/cases");
    await expect(page.getByRole("heading", { name: "Cases" })).toBeVisible();
    const { items, counts } = await api<CasesResponse>(page, "/cases?limit=500");

    for (const state of STATES) {
      const c = cases[state]!;
      const item = items.find((i) => i.id === c.caseId);
      expect(item, `GET /cases must list the seeded ${state} case`).toBeTruthy();
      expect(item!.state).toBe(state);
      const row = page.getByTestId(`case-row-${c.caseId}`);
      // The queue is capped at 100 rows; a seeded case past the cap is proven via its filter tab below.
      if ((await row.count()) === 0) continue;
      await expect(row).toContainText(customer.name);
      await expect(row).toContainText(c.number);
      await expect(page.getByTestId(`balance-${c.caseId}`)).toHaveText(usd(item!.invoice.balance_cents));
      await expect(page.getByTestId(`state-${c.caseId}`)).toHaveText(state);
      await expect(row).toContainText(NEXT_ACTION[state]);
      const blocker = page.getByTestId(`blocker-${c.caseId}`);
      if (item!.blocker_type) {
        await expect(blocker).toContainText(item!.blocker_type);
        await expect(blocker).toContainText(item!.blocker_confidence!.toFixed(2));
      } else {
        await expect(blocker).toHaveText("—");
      }
    }
    // Filter tabs carry the per-state counts and the All tab their sum.
    const total = Object.values(counts).reduce((a, b) => a + b, 0);
    await expect(page.getByTestId("state-filter-all")).toContainText(String(total));
    for (const [state, count] of Object.entries(counts)) {
      await expect(page.getByTestId(`state-filter-${state}`)).toContainText(String(count));
    }
  });

  test("each state tab narrows the queue to exactly that state's API rows; a bogus state means no filter", async () => {
    const { page } = s;
    await page.goto("/cases");
    for (const state of STATES) {
      await page.getByTestId(`state-filter-${state}`).click();
      await page.waitForURL(new RegExp(`/cases\\?state=${state}$`));
      await expect(page.getByTestId(`state-filter-${state}`)).toHaveAttribute("aria-current", "true");
      const { items } = await api<CasesResponse>(page, `/cases?state=${state}`);
      const rows = page.getByTestId("cases-table").locator("[data-testid^=case-row-]");
      await expect(rows).toHaveCount(items.length);
      await expect(page.getByTestId(`case-row-${cases[state]!.caseId}`)).toBeVisible();
      for (const item of items) expect(item.state).toBe(state);
    }
    await page.goto("/cases?state=NOT_A_STATE");
    await expect(page.getByTestId("state-filter-all")).toHaveAttribute("aria-current", "true");
    await expect(page.getByTestId("cases-table")).toBeVisible();
  });

  test("detail: undiagnosed case says so; a diagnosed one shows blocker, confidence and evidence that navigates", async () => {
    const { page } = s;
    await page.goto(`/cases?state=NEW`);
    await page.getByTestId(`case-row-${cases.NEW!.caseId}`).click();
    await page.waitForURL(new RegExp(`/cases/${cases.NEW!.caseId}$`));
    await expect(page.getByRole("heading", { name: `Case ${cases.NEW!.number}` })).toBeVisible();
    await expect(page.getByTestId("detail-state")).toHaveText("NEW");
    await expect(page.getByTestId("detail-blocker-pending")).toHaveText("Not diagnosed yet.");
    await expect(page.getByText("No evidence recorded.")).toBeVisible();
    await expect(page.getByTestId("detail-draft")).toHaveCount(0);

    const contacted = cases.CONTACTED!;
    await page.goto(`/cases/${contacted.caseId}`);
    const detail = await api<CaseDetail>(page, `/cases/${contacted.caseId}`);
    await expect(page.getByTestId("detail-state")).toHaveText("CONTACTED");
    await expect(page.getByTestId("detail-balance")).toHaveText(usd(detail.invoice.balance_cents));
    await expect(page.getByTestId("detail-blocker")).toHaveText("forgetfulness");
    await expect(page.getByTestId("detail-confidence")).toHaveText("0.80");
    await expect(page.getByText("Simple forgetfulness.")).toBeVisible();
    const evidence = page.getByTestId("detail-evidence");
    expect(await evidence.locator("li").count()).toBe(detail.evidence.length);
    for (let i = 0; i < detail.evidence.length; i++) {
      await expect(page.getByTestId(`evidence-${i}`)).toContainText(detail.evidence[i].note);
    }
    // Both refs link to the case's invoice (customer refs land there too: no customer screen yet).
    await expect(page.getByTestId("evidence-0").getByRole("link")).toHaveAttribute("href", `/invoices/${contacted.invoiceId}`);
    await expect(page.getByTestId("evidence-1").getByRole("link")).toHaveAttribute("href", `/invoices/${contacted.invoiceId}`);
    await page.getByTestId("evidence-0").getByRole("link").click();
    await page.waitForURL(new RegExp(`/invoices/${contacted.invoiceId}$`));
    await expect(page.getByRole("heading", { name: `Invoice ${contacted.number}` })).toBeVisible();
  });

  test("detail draft section: awaiting → 'Draft' + Approvals link; contacted → 'Sent email' with the sent text; rejected reason shown", async () => {
    const { page } = s;
    await page.goto(`/cases/${cases.AWAITING_APPROVAL!.caseId}`);
    await expect(page.getByRole("heading", { name: "Draft", exact: true })).toBeVisible();
    await expect(page.getByTestId("detail-draft")).toContainText("Awaiting your approval.");
    await page.getByRole("link", { name: "Review in Approvals" }).click();
    await page.waitForURL(/\/approvals$/);

    await page.goto(`/cases/${cases.CONTACTED!.caseId}`);
    await expect(page.getByRole("heading", { name: "Sent email" })).toBeVisible();
    await expect(page.getByTestId("detail-draft")).toContainText("the SENT text");
    await expect(page.getByTestId("detail-draft")).not.toContainText("the draft text");
    await expect(page.getByRole("link", { name: "Review in Approvals" })).toHaveCount(0);

    await page.goto(`/cases/${cases.DIAGNOSING!.caseId}`);
    await expect(page.getByText(`Rejected: ${REJECT_REASON}`)).toBeVisible();

    await page.goto(`/cases/${cases.BROKEN!.caseId}`);
    const broken = page.locator('dl[aria-label="Case fields"] div', { hasText: "Broken promises" });
    await expect(broken.locator("dd")).toHaveText("1");
    await expect(page.getByTestId("detail-state")).toHaveText("BROKEN");
  });

  test("tabs, thread link and back link navigate; back keeps the queue filter", async () => {
    const { page } = s;
    const c = cases.PROMISE_TO_PAY!;
    await page.goto("/cases?state=PROMISE_TO_PAY");
    await page.getByTestId(`case-row-${c.caseId}`).click();
    await page.waitForURL(new RegExp(`/cases/${c.caseId}$`));

    await page.getByRole("link", { name: "Agent activity" }).click();
    await page.waitForURL(/tab=agent/);
    await expect(page.getByTestId("agent-runs-empty")).toHaveText("No agent runs yet.");
    await page.getByRole("link", { name: "Case", exact: true }).click();
    await page.waitForURL(new RegExp(`/cases/${c.caseId}$`));

    await page.getByTestId("thread-link").click();
    await page.waitForURL(new RegExp(`/communications\\?case_id=${c.caseId}$`));
    await expect(page.getByRole("heading", { name: `Communications · ${c.number}` })).toBeVisible();
    await page.getByRole("link", { name: "Back to case" }).click();
    await page.waitForURL(new RegExp(`/cases/${c.caseId}$`));
    await page.getByRole("link", { name: "Back to cases" }).click();
    await page.waitForURL(/\/cases$/);

    // Browser back from a detail returns to the filtered queue, filter intact.
    await page.goto("/cases?state=PROMISE_TO_PAY");
    await page.getByTestId(`case-row-${c.caseId}`).click();
    await page.waitForURL(new RegExp(`/cases/${c.caseId}$`));
    await page.goBack();
    await page.waitForURL(/\/cases\?state=PROMISE_TO_PAY$/);
    await expect(page.getByTestId("state-filter-PROMISE_TO_PAY")).toHaveAttribute("aria-current", "true");
  });

  test("an unknown case id is a 404 page; a malformed id is an error", async () => {
    const { page } = s;
    await page.goto("/cases/00000000-0000-4000-8000-000000000000");
    await expect(page.getByText(/could not be found/i)).toBeVisible();
    await page.goto("/cases/nope");
    await expect(page.getByTestId("case-detail-error")).toBeVisible();
    expect((await apiRequest(page, "GET", "/cases/nope")).status()).toBe(422);
    expect((await apiRequest(page, "GET", "/cases?state=NOPE")).status()).toBe(422);
  });
});
