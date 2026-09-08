import { defineConfig } from "@playwright/test";

// The suite NEVER boots the app. Run `scripts/dev-local.sh up` first (or CI /
// `cbx.sh up` does the same); global.setup.ts refuses to start otherwise.
export default defineConfig({
  testDir: "./tests",
  // `next dev` compiles a route on its first request; the worker-driven specs
  // wait on real 5s polling passes and set their own longer budgets.
  timeout: 60_000,
  expect: { timeout: 10_000 },
  // Every spec signs in to the same dev tenant and seeds rows into it, so
  // specs that compare the screen against the API race each other in parallel.
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  globalSetup: "./global.setup.ts",
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: process.env.WEB_URL ?? "http://localhost:3000",
    trace: "retain-on-failure",
    video: "retain-on-failure",
  },
});
