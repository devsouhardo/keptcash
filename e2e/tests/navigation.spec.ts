import { expect, test } from "../helpers/test";
import { authedContext, ROLES, type Role } from "../helpers/session";

/**
 * Every screen, as every kind of user: the sidebar reaches each one, each
 * renders its heading (or its role-gate message), and the shell handles
 * unknown routes, the settings/MFA surface and a signed-in visit to /sign-in.
 */

const SCREENS: Array<[label: string, path: string, heading: string]> = [
  ["Dashboard", "/", "Dashboard"],
  ["Invoices", "/invoices", "Invoices"],
  ["Cases", "/cases", "Cases"],
  ["Approvals", "/approvals", "Approvals"],
  ["Communications", "/communications", "Communications"],
  ["Disputes", "/disputes", "Disputes"],
  ["Payments", "/payments", "Payments"],
  ["Analytics", "/analytics", "Analytics"],
  ["Integrations", "/integrations", "Integrations"],
  ["Audit", "/audit", "Audit"],
  ["Settings", "/settings", "Settings"],
];

for (const role of ROLES) {
  test(`${role}: the sidebar reaches every screen and each one renders for this role`, async ({ browser }) => {
    const context = await authedContext(browser, role);
    const page = await context.newPage();
    await page.goto("/");
    const nav = page.getByRole("navigation", { name: "Primary" });
    for (const [label, path, heading] of SCREENS) {
      await nav.getByRole("link", { name: label, exact: true }).click();
      await page.waitForURL(new RegExp(`${path.replace("/", "\\/")}$`));
      await expect(page.getByRole("heading", { name: heading, exact: true }).first()).toBeVisible();
      // Screens with a role gate say so plainly instead of erroring.
      if (path === "/audit") {
        if (role === "staff") await expect(page.getByTestId("audit-denied")).toBeVisible();
        else await expect(page.getByTestId("audit-table").or(page.getByTestId("audit-empty"))).toBeVisible();
      }
      // No screen falls into its generic "unable to load" branch.
      await expect(page.locator("[data-testid$=-error]")).toHaveCount(0);
    }
    await expect(page.getByTestId("api-status")).toHaveCount(0); // not on the dashboard any more
    await page.getByRole("link", { name: "Keptcash" }).click();
    await page.waitForURL(/\/$/);
    await expect(page.getByTestId("api-status")).toContainText(`${role}@dev.example.com`);
    await expect(page.getByTestId("api-status")).toContainText(`org:${role}`);
    await context.close();
  });
}

test("the role-gated controls appear only for the roles the API would let use them", async ({ browser }) => {
  const visible: Record<Role, boolean> = { staff: false, manager: true, admin: true };
  for (const role of ROLES) {
    const context = await authedContext(browser, role);
    const page = await context.newPage();
    await page.goto("/integrations");
    await expect(page.getByTestId("sync-now-qbo")).toHaveCount(visible[role] ? 1 : 0);
    await expect(page.getByTestId("nylas-actions")).toHaveCount(visible[role] ? 1 : 0);
    await context.close();
  }
});

test("settings mounts the account profile with the two-step verification surface", async ({ browser }) => {
  const context = await authedContext(browser, "staff");
  const page = await context.newPage();
  await page.goto("/settings");
  await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();
  await expect(page.getByText("Account, security, and two-factor authentication.")).toBeVisible();
  // Clerk's <UserProfile/> owns the MFA UI; the Security tab is where TOTP lives.
  await page.getByRole("button", { name: "Profile", exact: true }).first().click();
  await expect(page.getByText("staff@dev.example.com").first()).toBeVisible();
  await page.getByRole("button", { name: "Security", exact: true }).first().click();
  await expect(page.getByText("Two-step verification").first()).toBeVisible();
  await expect(page.getByText("Authenticator application").first()).toBeVisible();
  await context.close();
});

test("unknown routes and ids are 404 pages, not blank screens", async ({ browser }) => {
  const context = await authedContext(browser, "staff");
  const page = await context.newPage();
  for (const path of ["/does-not-exist", "/cases/00000000-0000-4000-8000-000000000000", "/invoices/00000000-0000-4000-8000-000000000000"]) {
    await page.goto(path);
    await expect(page.getByText(/could not be found/i)).toBeVisible();
  }
  await context.close();
});

test("a signed-in user visiting /sign-in is sent back into the app", async ({ browser }) => {
  const context = await authedContext(browser, "manager");
  const page = await context.newPage();
  await page.goto("/sign-in");
  await page.waitForURL(/\/$/);
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await context.close();
});
