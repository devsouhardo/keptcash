import { expect, test } from "@playwright/test";
import { API_URL } from "../helpers/env";

// Gate zero: the stack is actually up and wired together.
// Layered: client (page renders) -> server (api healthy) -> product (db reachable).

test("web shell renders", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "AI Cash Recovery" })).toBeVisible();
});

test("api is healthy and can reach the database", async ({ request }) => {
  const res = await request.get(`${API_URL}/healthz`);
  expect(res.status()).toBe(200);
  const body = await res.json();
  expect(body.ok).toBe(true);
  expect(body.db).toBe("up"); // asserts the REAL db connection, not just liveness
});
