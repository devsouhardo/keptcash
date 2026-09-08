import { expect, test } from "../helpers/test";
import { apiRequest, signedIn, type Signed } from "../helpers/api";
import { Seed } from "../helpers/seed";

/**
 * Communications screen (#30): the per-case thread — outbound draft/sent with
 * an edited badge, inbound replies with classification + confidence, bounce
 * and rejection markers, attachments, and the empty / missing / foreign
 * states. Seeded rather than waiting on the real Gmail reply pipeline.
 */

let s: Signed;
let seed: Seed;
let customer: { id: string; name: string };

test.describe("communications", () => {
  test.beforeAll(async ({ browser }) => {
    s = await signedIn(browser, "staff");
    seed = new Seed(s.tenantId);
    customer = seed.customer();
  });
  test.afterAll(async () => {
    seed.cleanup();
    await s.context.close();
  });

  test("the thread renders oldest first with direction, edit badge, classification and confidence per message", async () => {
    const { page } = s;
    const invoice = seed.invoice(customer.id, { amountCents: 10_000, dueDaysAgo: 30 });
    const caseId = seed.case(invoice.id, { state: "CONTACTED" });
    const tag = seed.stamp;
    const outbound = seed.communication(caseId, {
      direction: "outbound",
      draftBody: `Hi ${tag}, your invoice is overdue.`,
      sentBody: `Hi ${tag} team, your invoice is overdue. Please remit promptly.`,
      occurredDaysAgo: 3,
    });
    const inbound = seed.communication(caseId, {
      direction: "inbound",
      sentBody: `${tag}: we will pay next week.`,
      classification: "PAYMENT_SCHEDULED",
      confidence: 0.91,
      occurredDaysAgo: 2,
    });
    const verbatim = seed.communication(caseId, {
      direction: "outbound",
      draftBody: `${tag} follow-up`,
      sentBody: `${tag} follow-up`,
      occurredDaysAgo: 1,
    });

    await page.goto(`/cases/${caseId}`);
    await page.getByTestId("thread-link").click();
    await page.waitForURL(new RegExp(`/communications\\?case_id=${caseId}$`));
    await expect(page.getByRole("heading", { name: `Communications · ${invoice.number}` })).toBeVisible();
    await expect(page.getByText(customer.name)).toBeVisible();

    const ids = await page.locator("[data-testid^=thread-item-]").evaluateAll((els) =>
      els.map((el) => el.getAttribute("data-testid")!.replace("thread-item-", "")),
    );
    expect(ids).toEqual([outbound, inbound, verbatim]);

    await expect(page.getByTestId(`direction-${outbound}`)).toHaveText("Outbound");
    await expect(page.getByTestId(`body-${outbound}`)).toContainText("Please remit promptly.");
    await expect(page.getByTestId(`edited-${outbound}`)).toBeVisible();
    await expect(page.getByTestId(`edited-${verbatim}`)).toHaveCount(0);

    await expect(page.getByTestId(`direction-${inbound}`)).toHaveText("Inbound");
    await expect(page.getByTestId(`body-${inbound}`)).toContainText("we will pay next week");
    await expect(page.getByTestId(`classification-${inbound}`)).toContainText("PAYMENT_SCHEDULED");
    await expect(page.getByTestId(`confidence-${inbound}`)).toHaveText("0.91");
    await expect(page.getByTestId(`low-confidence-${inbound}`)).toHaveCount(0);
    await expect(page.getByTestId(`edited-${inbound}`)).toHaveCount(0);
    await expect(page.getByText("None on this case.")).toBeVisible();

    await page.getByRole("link", { name: "Back to case" }).click();
    await page.waitForURL(new RegExp(`/cases/${caseId}$`));
  });

  test("a low-confidence classification, a bounce, a rejection and an attachment are each visibly marked", async () => {
    const { page } = s;
    const invoice = seed.invoice(customer.id, { amountCents: 10_000, dueDaysAgo: 30 });
    const caseId = seed.case(invoice.id, { state: "CONTACTED" });
    const lowConf = seed.communication(caseId, { direction: "inbound", sentBody: "not sure what this means", classification: "GENERAL_QUERY", confidence: 0.4, occurredDaysAgo: 3 });
    const bounced = seed.communication(caseId, { direction: "outbound", draftBody: "d", sentBody: "d", bouncedDaysAgo: 2, occurredDaysAgo: 2 });
    const rejected = seed.communication(caseId, { direction: "outbound", draftBody: "too pushy", rejectReason: "tone", occurredDaysAgo: 1 });
    const doc = seed.document({ caseId, customerId: customer.id, filename: "PO-4711.pdf", docType: "purchase_order" });

    await page.goto(`/communications?case_id=${caseId}`);
    await expect(page.getByTestId(`low-confidence-${lowConf}`)).toContainText("low, floor 0.75");
    await expect(page.getByTestId(`bounced-${bounced}`)).toHaveText("bounced");
    await expect(page.getByTestId(`thread-item-${rejected}`)).toContainText("Rejected: tone");
    await expect(page.getByTestId(`attachment-${doc}`)).toContainText("PO-4711.pdf");
    await expect(page.getByTestId(`attachment-${doc}`)).toContainText("purchase_order");
  });

  test("empty thread, no case selected, an unknown case and a malformed id each explain themselves", async () => {
    const { page } = s;
    const invoice = seed.invoice(customer.id, { amountCents: 10_000, dueDaysAgo: 30 });
    const caseId = seed.case(invoice.id, { state: "NEW" });
    await page.goto(`/communications?case_id=${caseId}`);
    await expect(page.getByTestId("thread-empty")).toContainText("No communications on this case yet.");

    await page.goto("/communications");
    await expect(page.getByRole("heading", { name: "Communications" })).toBeVisible();
    await expect(page.getByText("Open a case's thread from its Case detail page.")).toBeVisible();

    await page.goto("/communications?case_id=00000000-0000-4000-8000-000000000000");
    await expect(page.getByTestId("communications-error")).toHaveText("Case not found.");
    await page.goto("/communications?case_id=nope");
    await expect(page.getByTestId("communications-error")).toBeVisible();
    expect((await apiRequest(page, "GET", "/communications?case_id=nope")).status()).toBe(422);
    expect((await apiRequest(page, "GET", "/communications")).status()).toBe(422);
  });
});
