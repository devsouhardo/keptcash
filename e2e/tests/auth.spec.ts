import { expect, test } from "@playwright/test";
import { setupClerkTestingToken } from "@clerk/testing/playwright";
import { completeTotpChallengeIfPresent } from "../helpers/session";

// Needs CLERK_SECRET_KEY + NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY (Doppler project
// `keptcash`, or .env) and SEED_ADMIN_PASSWORD for the seeded admin created by
// `backend/app/seed_dev.py`. See docs/TESTING.md.

const ADMIN_EMAIL = "admin@dev.example.com";

function seedPassword(): string {
  const value = process.env.SEED_ADMIN_PASSWORD;
  if (!value) throw new Error("auth.spec: SEED_ADMIN_PASSWORD is required");
  return value;
}

test("seeded admin signs in through the real UI and reaches an authenticated API", async ({ page }) => {
  await setupClerkTestingToken({ page });

  await page.goto("/sign-in");
  await page.getByLabel("Email address", { exact: true }).fill(ADMIN_EMAIL);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await page.getByLabel("Password", { exact: true }).fill(seedPassword());
  await page.getByRole("button", { name: "Continue", exact: true }).click();

  // The seeded admin is TOTP-enrolled since #47, so Clerk challenges for a
  // second factor here. Shared with authedContext so there is one
  // implementation of the challenge, and it is a real computed code.
  await completeTotpChallengeIfPresent(page);

  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();

  // Layered: the dashboard makes its own server-side call to the FastAPI
  // backend with this session, and echoes back the identity it got.
  await expect(page.getByText("API connected")).toBeVisible();
  await expect(page.getByText(ADMIN_EMAIL)).toBeVisible();
});

test("wrong password shows Clerk's error and mints no session", async ({ page, context }) => {
  await setupClerkTestingToken({ page });

  await page.goto("/sign-in");
  await page.getByLabel("Email address", { exact: true }).fill(ADMIN_EMAIL);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await page.getByLabel("Password", { exact: true }).fill("definitely-wrong-password");
  await page.getByRole("button", { name: "Continue", exact: true }).click();

  await expect(page.getByTestId("form-feedback-error")).toHaveText(/password is incorrect/i);
  await expect(page).not.toHaveURL(/\/$/);

  const cookies = await context.cookies();
  expect(cookies.some((cookie) => cookie.name === "__session")).toBe(false);
});
