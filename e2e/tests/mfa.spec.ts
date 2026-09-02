import { expect, test } from "@playwright/test";
import { setupClerkTestingToken } from "@clerk/testing/playwright";
import { authedContext } from "../helpers/session";

// Needs CLERK_SECRET_KEY (to push a known TOTP secret via Clerk's Backend API),
// E2E_TOTP_SECRET (the known base32 secret) and SEED_ADMIN_PASSWORD. See
// docs/TESTING.md and e2e/helpers/session.ts.
//
// backend/app/seed_dev.py's MFA_EXPIRED_USER_EMAIL: one extra staff user
// mirrored locally with a `created_at` already past the default 7-day grace
// window (backend/app/auth.py's `_enforce_mfa_policy`). Never enrolled and
// never touched by authedContext — it exists solely to prove the banner.
const MFA_EXPIRED_EMAIL = "mfa-expired@dev.example.com";

function seedPassword(): string {
  const value = process.env.SEED_ADMIN_PASSWORD;
  if (!value) throw new Error("mfa.spec: SEED_ADMIN_PASSWORD is required");
  return value;
}

test("an enrolled user completes sign-in with a real computed TOTP code", async ({ browser }) => {
  // authedContext's signIn() (e2e/helpers/session.ts) now enrolls this role's
  // seeded user with E2E_TOTP_SECRET via Clerk's Backend API and answers the
  // real challenge with a computed code — never a bypass. If the challenge
  // step fails, this call throws (Playwright times out waiting for the
  // post-login URL) rather than silently succeeding.
  const context = await authedContext(browser, "staff");
  const page = await context.newPage();
  await page.goto("/");

  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  // Still inside the tenant's grace window today, so no banner — this is the
  // "ordinary" path every other spec's authedContext() call also exercises.
  await expect(page.getByTestId("mfa-banner")).toHaveCount(0);

  await context.close();
});

test("the mfa banner shows for a seeded user past their grace window", async ({ page }) => {
  await setupClerkTestingToken({ page });

  // Deliberately NOT authedContext: this user is unenrolled by design (see
  // MFA_EXPIRED_USER_EMAIL above), so it signs in with just email + password,
  // same as every other spec's ordinary path — proving that path still works
  // for an unenrolled user, then that the layout's API probe surfaces the
  // banner once that user's own calls start 403ing.
  await page.goto("/sign-in");
  await page.getByLabel("Email address", { exact: true }).fill(MFA_EXPIRED_EMAIL);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await page.getByLabel("Password", { exact: true }).fill(seedPassword());
  await page.getByRole("button", { name: "Continue", exact: true }).click();

  await expect(page).toHaveURL(/\/$/);

  const banner = page.getByTestId("mfa-banner");
  await expect(banner).toBeVisible();
  await expect(banner).toContainText("Two-factor required by");
  await expect(banner.getByRole("link", { name: "Settings" })).toHaveAttribute("href", "/settings");

  // Hard-blocks nothing client-side: the rest of the shell still renders.
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
});
