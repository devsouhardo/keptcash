import { expect, test } from "../helpers/test";

/**
 * The deployed site (Dokploy VPS behind Cloudflare, docs/DEPLOY.md), checked
 * read-only: nothing signs in and nothing is written. It proves the public
 * host, its api, its database and its auth gate are up. Set
 * E2E_DEPLOY_URL=off to skip (a machine with no route to it).
 */

const DEPLOY_URL = process.env.E2E_DEPLOY_URL ?? "https://keptcash.tuiber.com";

test.describe("deployed site", () => {
  test.skip(DEPLOY_URL === "off", "SKIPPED — E2E_DEPLOY_URL=off");

  test("api healthz reports ok with the database up, through the same-origin /api proxy", async ({ request }) => {
    const res = await request.get(`${DEPLOY_URL}/api/healthz`);
    expect(res.status(), `${DEPLOY_URL}/api/healthz`).toBe(200);
    expect(await res.json()).toEqual({ ok: true, db: "up" });
  });

  test("the auth gate holds: app routes bounce to sign-in, the api refuses anonymous calls", async ({ request, page }) => {
    for (const path of ["/", "/cases", "/approvals", "/payments"]) {
      const res = await request.get(`${DEPLOY_URL}${path}`, { maxRedirects: 0 });
      expect([307, 308, 302].includes(res.status()), `${path} → ${res.status()}`).toBe(true);
      expect(res.headers().location).toContain("/sign-in");
    }
    for (const path of ["/api/me", "/api/cases", "/api/dashboard"]) {
      expect((await request.get(`${DEPLOY_URL}${path}`)).status(), path).toBe(401);
    }
    await page.goto(`${DEPLOY_URL}/sign-in`);
    await expect(page.getByRole("heading", { name: /sign in/i })).toBeVisible();
    await expect(page.getByLabel("Email address", { exact: true })).toBeVisible();
  });
});
