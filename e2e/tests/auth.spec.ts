import { expect, test } from "../helpers/test";
import { setupClerkTestingToken } from "@clerk/testing/playwright";
import { ACCOUNTS, authedContext, completeTotpChallengeIfPresent, seedPassword } from "../helpers/session";

/**
 * The real sign-in flow through Clerk's UI, once (every other spec reuses
 * the storage state authedContext saves): password + TOTP, the wrong-password
 * and wrong-code paths, sign-out, an abandoned sign-in, and the redirect
 * back to the page a signed-out user was trying to reach.
 */

test("the seeded admin signs in with password + TOTP and reaches an authenticated API", async ({ page }) => {
  await setupClerkTestingToken({ page });
  await page.goto("/sign-in");
  await page.getByLabel("Email address", { exact: true }).fill(ACCOUNTS.admin);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await page.getByLabel("Password", { exact: true }).fill(seedPassword());
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  // The seeded users are TOTP-enrolled: a real computed code answers the challenge.
  await completeTotpChallengeIfPresent(page);

  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  // Layered: the dashboard makes its own server-side call to FastAPI with this session.
  await expect(page.getByText("API connected")).toBeVisible();
  await expect(page.getByText(ACCOUNTS.admin)).toBeVisible();
});

test("wrong password shows Clerk's error and mints no session", async ({ page, context }) => {
  await setupClerkTestingToken({ page });
  await page.goto("/sign-in");
  await page.getByLabel("Email address", { exact: true }).fill(ACCOUNTS.admin);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await page.getByLabel("Password", { exact: true }).fill("definitely-wrong-password");
  await page.getByRole("button", { name: "Continue", exact: true }).click();

  await expect(page.getByTestId("form-feedback-error")).toHaveText(/password is incorrect/i);
  await expect(page).not.toHaveURL(/\/$/);
  expect((await context.cookies()).some((c) => c.name === "__session")).toBe(false);
});

test("a wrong TOTP code is rejected and the app stays locked", async ({ page }) => {
  await setupClerkTestingToken({ page });
  await page.goto("/sign-in");
  await page.getByLabel("Email address", { exact: true }).fill(ACCOUNTS.staff);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await page.getByLabel("Password", { exact: true }).fill(seedPassword());
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  const input = page.getByRole("textbox", { name: "Enter verification code" });
  await expect(input).toBeVisible();
  await input.pressSequentially("000000");
  await expect(page.getByTestId("form-feedback-error")).toBeVisible();
  await expect(page).toHaveURL(/\/sign-in/);
  await page.goto("/cases");
  await expect(page).toHaveURL(/\/sign-in/);
});

test("an abandoned sign-in leaves the app locked", async ({ page }) => {
  await setupClerkTestingToken({ page });
  await page.goto("/sign-in");
  await page.getByLabel("Email address", { exact: true }).fill(ACCOUNTS.manager);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await expect(page.getByLabel("Password", { exact: true })).toBeVisible();
  // Walks away before the password: every app route still bounces to sign-in.
  await page.goto("/");
  await expect(page).toHaveURL(/\/sign-in/);
  await page.goto("/approvals");
  await expect(page).toHaveURL(/\/sign-in/);
});

test("a signed-out user deep-linking into the app lands on that page after signing in", async ({ page }) => {
  await setupClerkTestingToken({ page });
  await page.goto("/payments");
  await expect(page).toHaveURL(/\/sign-in/);
  await page.getByLabel("Email address", { exact: true }).fill(ACCOUNTS.staff);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await page.getByLabel("Password", { exact: true }).fill(seedPassword());
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await completeTotpChallengeIfPresent(page);
  // The page the user asked for, not the dashboard: the sign-in redirect must
  // carry the original URL through (frontend/middleware.ts unauthenticatedUrl).
  await expect(page).toHaveURL(/\/payments$/);
  await expect(page.getByRole("heading", { name: "Payments" })).toBeVisible();
});

test("sign out from the user menu ends the session; protected pages bounce to sign-in", async ({ browser }) => {
  const context = await authedContext(browser, "staff");
  const page = await context.newPage();
  await page.goto("/");
  await page.getByRole("button", { name: /open user menu/i }).click();
  await page.getByRole("menuitem", { name: /sign out/i }).or(page.getByRole("button", { name: /sign out/i })).first().click();
  await expect(page).toHaveURL(/\/sign-in/);
  await page.goto("/cases");
  await expect(page).toHaveURL(/\/sign-in/);
  expect((await context.cookies()).some((c) => c.name === "__session")).toBe(false);
  await context.close();
  // This context's storage state on disk is now stale; drop it so the next
  // spec signs in again instead of inheriting a revoked session.
  const { rmSync } = await import("node:fs");
  const path = await import("node:path");
  rmSync(path.join(__dirname, "..", ".auth", "staff.json"), { force: true });
});
