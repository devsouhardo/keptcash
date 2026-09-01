import { expect, test } from "@playwright/test";
import { authedContext } from "../helpers/session";

test("unauthenticated users are sent to Clerk sign-in", async ({ page }) => {
  await page.goto("/");

  await expect(page).toHaveURL(/\/sign-in/);
  await expect(page.getByRole("heading", { name: /sign in/i })).toBeVisible();
});

test("an authenticated user sees the dashboard shell and identity", async ({ browser }) => {
  const context = await authedContext(browser);
  const page = await context.newPage();

  await page.goto("/");

  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  const navigation = page.getByRole("navigation", { name: "Primary" });
  await expect(navigation).toBeVisible();
  for (const label of [
    "Dashboard",
    "Invoices",
    "Cases",
    "Approvals",
    "Communications",
    "Disputes",
    "Payments",
    "Integrations",
    "Audit",
  ]) {
    await expect(navigation.getByRole("link", { name: label, exact: true })).toBeVisible();
  }
  await expect(page.getByText("API connected")).toBeVisible();

  await context.close();
});
