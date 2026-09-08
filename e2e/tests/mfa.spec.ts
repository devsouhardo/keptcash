import { expect, test } from "../helpers/test";
import { setupClerkTestingToken } from "@clerk/testing/playwright";
import { ACCOUNTS, authedContext, seedPassword } from "../helpers/session";

/**
 * The MFA policy (#46/#47): an enrolled user signs in with a real computed
 * code (authedContext does exactly that); a seeded user past the grace
 * window who never enrolled still gets in, but every screen shows the
 * deadline banner and the API refuses their data with 403 mfa_required.
 */

test("an enrolled user completes sign-in with a real computed TOTP code and sees no banner", async ({ browser }) => {
  const context = await authedContext(browser, "staff");
  const page = await context.newPage();
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByTestId("mfa-banner")).toHaveCount(0);
  await context.close();
});

test("a user past the grace window sees the banner on every screen and the API refuses their data", async ({ page }) => {
  await setupClerkTestingToken({ page });
  // Deliberately NOT authedContext: this user is unenrolled by design
  // (backend/app/seed_dev.py MFA_EXPIRED_USER_EMAIL, created_at backdated 30 days).
  await page.goto("/sign-in");
  await page.getByLabel("Email address", { exact: true }).fill(ACCOUNTS.expired);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await page.getByLabel("Password", { exact: true }).fill(seedPassword());
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await expect(page).toHaveURL(/\/$/);

  const banner = page.getByTestId("mfa-banner");
  await expect(banner).toBeVisible();
  await expect(banner).toContainText("Two-factor required by");
  await expect(banner.getByRole("link", { name: "Settings" })).toHaveAttribute("href", "/settings");
  // The shell still renders; the data does not pretend to be there.
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByTestId("dashboard-error")).toContainText("hidden until two-factor authentication is set up");
  await expect(page.getByTestId("api-status")).toContainText("Two-factor required");

  for (const path of ["/invoices", "/cases", "/payments"]) {
    await page.goto(path);
    await expect(page.getByTestId("mfa-banner")).toBeVisible();
  }
  await page.goto("/settings");
  await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();
});
