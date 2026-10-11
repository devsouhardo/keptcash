import { expect, test } from "../helpers/test";
import { api, signedIn, type Signed } from "../helpers/api";
import { Seed } from "../helpers/seed";

/**
 * The shell's interaction layer: the ⌘K palette (jump + action), G-chord page
 * jumps, J/K row focus with the cases peek, compact density, and the
 * sidebar's live queue counts. Seeds its own cases so every surface has
 * something real to find.
 */

let s: Signed;
let seed: Seed;
let contacted: { caseId: string; customer: string; number: string; reply: string };

test.describe("interactions", () => {
  test.beforeAll(async ({ browser }) => {
    s = await signedIn(browser, "staff");
    seed = new Seed(s.tenantId);
    const customer = seed.customer();
    const invoice = seed.invoice(customer.id, { amountCents: 43_210, dueDaysAgo: 20, poReference: "PO-7" });
    const caseId = seed.case(invoice.id, {
      state: "CONTACTED",
      blockerType: "forgetfulness",
      blockerConfidence: 0.8,
      evidence: [{ entity: "invoice", id: invoice.id, field: "due_date", note: "20 days overdue" }],
    });
    const reply = `${seed.stamp} we will pay on Friday`;
    seed.communication(caseId, { direction: "inbound", sentBody: reply, classification: "PAYMENT_SCHEDULED", confidence: 0.9 });
    contacted = { caseId, customer: customer.name, number: invoice.number, reply };

    // One draft in the queue so the Approvals count is never zero here.
    const other = seed.invoice(customer.id, { amountCents: 10_000, dueDaysAgo: 15 });
    const awaiting = seed.case(other.id, { state: "AWAITING_APPROVAL", blockerType: "forgetfulness", blockerConfidence: 0.8 });
    seed.communication(awaiting, { direction: "outbound", draftBody: "Please remit." });
  });

  test.afterAll(async () => {
    seed.cleanup();
    await s.context.close();
  });

  test("⌘K finds a case by its invoice number and opens it", async () => {
    const { page } = s;
    await page.goto("/");
    await page.keyboard.press("ControlOrMeta+k");
    const palette = page.getByTestId("palette");
    await expect(palette).toBeVisible();
    await palette.getByRole("textbox", { name: "Command" }).fill(contacted.number);
    // An exact invoice number ranks its own case and invoice above fuzzier neighbours.
    await expect(palette.getByRole("option").first()).toContainText(contacted.number);
    await palette.getByRole("option").filter({ hasText: `${contacted.customer} · ${contacted.number}` }).click();
    await page.waitForURL(new RegExp(`/cases/${contacted.caseId}$`));
    await expect(page.getByRole("heading", { name: `Case ${contacted.number}` })).toBeVisible();
    await expect(palette).toHaveCount(0);
  });

  test("a palette action reports the API's answer: staff cannot start a QuickBooks sync", async () => {
    const { page } = s;
    await page.goto("/");
    await page.getByTestId("palette-trigger").click();
    await page.getByRole("textbox", { name: "Command" }).fill("sync quickbooks");
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("toast")).toContainText("Only managers can start a sync.");
  });

  test("G then C jumps to Cases; hovering a row peeks at it, J moves keyboard focus and the peek follows", async () => {
    const { page } = s;
    await page.goto("/");
    await page.keyboard.press("g");
    await page.keyboard.press("c");
    await page.waitForURL(/\/cases$/);

    await page.getByTestId(`case-row-${contacted.caseId}`).hover();
    const peek = page.getByTestId("case-peek");
    await expect(peek).toContainText(contacted.customer);
    await expect(peek).toContainText("Simple forgetfulness.");
    await expect(peek).toContainText(contacted.reply); // the latest message, fetched for the peek

    await page.keyboard.press("j");
    const first = page.locator("[data-testid^=case-row-]").first();
    await expect(first).toBeFocused();
    await expect(first).toHaveAttribute("aria-current", "true");
  });

  test("⇧D switches to compact rows and the choice survives a reload", async () => {
    const { page } = s;
    await page.goto("/cases");
    const html = page.locator("html");
    await page.keyboard.press("Shift+D");
    await expect(html).toHaveAttribute("data-density", "compact");
    await page.reload();
    await expect(html).toHaveAttribute("data-density", "compact");
    await page.keyboard.press("Shift+D");
    await expect(html).toHaveAttribute("data-density", "comfortable");
  });

  test("the sidebar shows the live queue sizes without changing the links' names", async () => {
    const { page } = s;
    await page.goto("/");
    const { counts } = await api<{ counts: Record<string, number> }>(page, "/cases?limit=1");
    const unmatched = await api<{ items: unknown[] }>(page, "/payments/unmatched");
    await expect(page.getByTestId("nav-count-approvals")).toHaveText(String(counts.AWAITING_APPROVAL));
    if (counts.DISPUTED) await expect(page.getByTestId("nav-count-disputes")).toHaveText(String(counts.DISPUTED));
    else await expect(page.getByTestId("nav-count-disputes")).toHaveCount(0);
    if (unmatched.items.length) await expect(page.getByTestId("nav-count-payments")).toHaveText(String(unmatched.items.length));
    else await expect(page.getByTestId("nav-count-payments")).toHaveCount(0);
    const nav = page.getByRole("navigation", { name: "Primary" });
    await expect(nav.getByRole("link", { name: "Approvals", exact: true })).toHaveAttribute("href", "/approvals");
  });
});
