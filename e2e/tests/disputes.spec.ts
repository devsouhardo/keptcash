import { expect, test } from "../helpers/test";
import { api, apiPost, apiRequest, auditFor, signedIn, type CaseDetail, type Signed } from "../helpers/api";
import { Seed } from "../helpers/seed";

/**
 * Disputes (#29/#30): staff flags a customer claim (API — the screen has no
 * flag control yet), the dispute lands in the human queue with prepared
 * side-by-side context, a manager resolves or escalates; staff is read-only.
 */

type Dispute = {
  id: string;
  case_id: string;
  resolution: string | null;
  outcome_amount_cents: number | null;
  resolved_by: string | null;
  context: { side_by_side: { claimed: { text: string }; invoiced: { amount_cents: number; terms: string | null } } };
};
type DisputeList = { items: Array<{ id: string; case_id: string; reason_claimed: string; resolution: string | null }> };

let staff: Signed;
let manager: Signed;
let seed: Seed;
let customer: { id: string; name: string };

/** A CONTACTED case ready to be disputed, or one already DISPUTED with an open dispute row. */
function contactedCase() {
  const invoice = seed.invoice(customer.id, { amountCents: 50_000, dueDaysAgo: 20, poReference: "PO-7" });
  const caseId = seed.case(invoice.id, { state: "CONTACTED", blockerType: "forgetfulness", blockerConfidence: 0.8 });
  seed.communication(caseId, { direction: "outbound", draftBody: "Subject: x\n\ndraft", sentBody: "Subject: x\n\nsent", occurredDaysAgo: 2 });
  return { caseId, invoice };
}
function disputedCase(reason: string) {
  const invoice = seed.invoice(customer.id, { amountCents: 50_000, dueDaysAgo: 20 });
  const caseId = seed.case(invoice.id, { state: "DISPUTED" });
  const disputeId = seed.dispute(caseId, reason);
  return { caseId, invoice, disputeId };
}

test.describe("disputes", () => {
  test.beforeAll(async ({ browser }) => {
    staff = await signedIn(browser, "staff");
    manager = await signedIn(browser, "manager");
    seed = new Seed(staff.tenantId);
    customer = seed.customer({ terms: "Net 30" });
  });
  test.afterAll(async () => {
    seed.cleanup();
    await staff.context.close();
    await manager.context.close();
  });

  test("staff flags a customer claim: the case is DISPUTED and the dispute appears in the queue with its context", async () => {
    const { page } = staff;
    const c = contactedCase();
    const reason = `${seed.stamp} says the shipment was short by two pallets`;
    const flagged = await apiPost<{ dispute_id: string; state: string }>(page, `/cases/${c.caseId}/flag-dispute`, { reason_claimed: reason });
    expect(flagged.state).toBe("DISPUTED");

    const trail = await auditFor(manager.page, "collection_case", c.caseId);
    expect(trail.find((e) => e.after?.event === "REPLY_DISPUTE")?.actor_type).toBe("user");

    await page.goto(`/disputes?dispute=${flagged.dispute_id}`);
    await expect(page.getByRole("heading", { name: "Disputes" })).toBeVisible();
    const row = page.getByTestId(`dispute-row-${flagged.dispute_id}`);
    await expect(row).toHaveAttribute("aria-current", "true");
    await expect(row).toContainText(customer.name);
    await expect(row).toContainText(c.invoice.number);
    const detail = await api<Dispute>(page, `/disputes/${flagged.dispute_id}`);
    expect(detail.context.side_by_side.claimed.text).toBe(reason);
    expect(detail.context.side_by_side.invoiced.terms).toBe("Net 30");
    const side = page.getByTestId("side-by-side");
    await expect(side).toContainText(reason);
    await expect(side).toContainText("Net 30");
    await expect(side).toContainText("1 prior message");
    await expect(page.getByTestId("staff-read-only")).toBeVisible();
    await expect(page.getByTestId("resolve-button")).toHaveCount(0);

    await page.goto(`/cases/${c.caseId}`);
    await expect(page.getByTestId("detail-state")).toHaveText("DISPUTED");
    await page.goto("/cases?state=DISPUTED");
    await expect(page.getByTestId(`case-row-${c.caseId}`)).toContainText("Resolve dispute");
  });

  test("flag validation: blank reason 422, a closed case 409, an unknown case 404", async () => {
    const { page } = staff;
    const c = contactedCase();
    expect((await apiRequest(page, "POST", `/cases/${c.caseId}/flag-dispute`, { reason: "  " })).status()).toBe(422);
    const closedInvoice = seed.invoice(customer.id, { amountCents: 1_000, balanceCents: 0, dueDaysAgo: 40 });
    const closedCase = seed.case(closedInvoice.id, { state: "CLOSED", closedDaysAgo: 1 });
    const res = await apiRequest(page, "POST", `/cases/${closedCase}/flag-dispute`, { reason: "late claim" });
    expect(res.status()).toBe(409);
    expect(await res.json()).toMatchObject({ detail: { code: "invalid_state", state: "CLOSED" } });
    expect(
      (await apiRequest(page, "POST", "/cases/00000000-0000-4000-8000-000000000000/flag-dispute", { reason: "x" })).status(),
    ).toBe(404);
  });

  test("manager resolves via the form: dollars become cents, the dispute is recorded and the case resumes", async () => {
    const { page, userId } = manager;
    const d = disputedCase(`${seed.stamp} claims a duplicate charge`);
    await page.goto(`/disputes?dispute=${d.disputeId}`);
    await expect(page.getByTestId(`dispute-row-${d.disputeId}`)).toContainText("duplicate charge");
    await expect(page.getByTestId("resolve-button")).toBeDisabled();

    const resolution = `Checked the ledger: charge is valid ${Date.now()}`;
    await page.getByTestId("resolution-text").fill(resolution);
    await page.getByTestId("outcome-amount").fill("12.34");
    await expect(page.getByTestId("resolve-button")).toHaveText("Resolve + resume");
    await page.getByTestId("resolve-button").click();
    await expect(page.getByTestId(`dispute-row-${d.disputeId}`)).toHaveCount(0);

    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${d.caseId}`)).state).toBe("CONTACTED");
    const resolved = await api<Dispute>(page, `/disputes/${d.disputeId}`);
    expect(resolved.resolution).toBe(resolution);
    expect(resolved.outcome_amount_cents).toBe(1234);
    expect(resolved.resolved_by).toBe(userId);
    const event = (await auditFor(page, "dispute", d.disputeId)).find((e) => e.action === "dispute_resolved");
    expect(event?.actor_type).toBe("user");
    expect(event?.after).toMatchObject({ resolution, outcome_amount_cents: 1234, escalate: false, state: "CONTACTED" });

    const { items: resolvedList } = await api<DisputeList>(page, "/disputes?status=resolved");
    expect(resolvedList.find((i) => i.id === d.disputeId)?.resolution).toBe(resolution);
    const { items: openList } = await api<DisputeList>(page, "/disputes");
    expect(openList.some((i) => i.id === d.disputeId)).toBe(false);
    expect((await apiRequest(page, "GET", "/disputes?status=bogus")).status()).toBe(422);
  });

  test("manager escalates instead: the case lands in HUMAN_REVIEW", async () => {
    const { page } = manager;
    const d = disputedCase(`${seed.stamp} refuses the whole invoice`);
    await page.goto(`/disputes?dispute=${d.disputeId}`);
    await page.getByTestId("resolution-text").fill(`Unresolved, a person owns it ${Date.now()}`);
    await page.getByTestId("outcome-amount").fill("0");
    await page.getByTestId("escalate-checkbox").check();
    await expect(page.getByTestId("resolve-button")).toHaveText("Resolve + escalate");
    await page.getByTestId("resolve-button").click();
    await expect(page.getByTestId(`dispute-row-${d.disputeId}`)).toHaveCount(0);
    await expect.poll(async () => (await api<CaseDetail>(page, `/cases/${d.caseId}`)).state).toBe("HUMAN_REVIEW");
    await page.goto(`/cases/${d.caseId}`);
    await expect(page.getByTestId("detail-state")).toHaveText("HUMAN_REVIEW");
  });

  test("form guards: negative or non-numeric outcome, or blank notes, keep the button disabled; the API rejects the same", async () => {
    const { page } = manager;
    const d = disputedCase(`${seed.stamp} guard case`);
    await page.goto(`/disputes?dispute=${d.disputeId}`);
    const button = page.getByTestId("resolve-button");
    await page.getByTestId("resolution-text").fill("notes");
    await page.getByTestId("outcome-amount").fill("-5");
    await expect(button).toBeDisabled();
    await page.getByTestId("outcome-amount").fill("abc");
    await expect(button).toBeDisabled();
    await page.getByTestId("outcome-amount").fill("10");
    await expect(button).toBeEnabled();
    await page.getByTestId("resolution-text").fill("   ");
    await expect(button).toBeDisabled();

    expect((await apiRequest(page, "POST", `/cases/${d.caseId}/resolve-dispute`, { resolution: " ", outcome_amount_cents: 0 })).status()).toBe(422);
    expect((await apiRequest(page, "POST", `/cases/${d.caseId}/resolve-dispute`, { resolution: "x", outcome_amount_cents: -1 })).status()).toBe(422);
    expect((await api<CaseDetail>(page, `/cases/${d.caseId}`)).state).toBe("DISPUTED");
  });

  test("stale screen: resolving a dispute a colleague already resolved shows the API's error verbatim", async () => {
    const { page } = manager;
    const d = disputedCase(`${seed.stamp} raced`);
    await page.goto(`/disputes?dispute=${d.disputeId}`);
    await page.getByTestId("resolution-text").fill("mine");
    await page.getByTestId("outcome-amount").fill("0");
    await apiPost(page, `/cases/${d.caseId}/resolve-dispute`, { resolution: "theirs", outcome_amount_cents: 0, escalate: false });

    await page.getByTestId("resolve-button").click();
    const error = page.getByTestId("resolve-error");
    await expect(error).toContainText("404");
    await expect(error).toContainText("Open dispute not found");
    expect((await api<Dispute>(page, `/disputes/${d.disputeId}`)).resolution).toBe("theirs");
  });

  test("a resolved dispute deep link falls back to the open queue; staff cannot resolve through the API", async () => {
    const d = disputedCase(`${seed.stamp} staff attempt`);
    const res = await apiRequest(staff.page, "POST", `/cases/${d.caseId}/resolve-dispute`, { resolution: "x", outcome_amount_cents: 0 });
    expect(res.status()).toBe(403);
    expect((await api<CaseDetail>(staff.page, `/cases/${d.caseId}`)).state).toBe("DISPUTED");

    await apiPost(manager.page, `/cases/${d.caseId}/resolve-dispute`, { resolution: "done", outcome_amount_cents: 0, escalate: false });
    await manager.page.goto(`/disputes?dispute=${d.disputeId}`);
    await expect(manager.page.getByTestId(`dispute-row-${d.disputeId}`)).toHaveCount(0);
    const { items } = await api<DisputeList>(manager.page, "/disputes");
    if (items.length === 0) {
      await expect(manager.page.getByTestId("disputes-empty")).toBeVisible();
    } else {
      await expect(manager.page.locator("[data-testid^=dispute-row-][aria-current=true]")).toHaveCount(1);
    }
  });
});
