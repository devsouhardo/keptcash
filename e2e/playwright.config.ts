import { defineConfig } from "@playwright/test";

// The suite NEVER boots the app. Run `scripts/dev-local.sh up` first (or CI does the same).
export default defineConfig({
  testDir: "./tests",
  timeout: 30_000,
  retries: process.env.CI ? 1 : 0,
  globalSetup: "./global.setup.ts",
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: process.env.WEB_URL ?? "http://localhost:3000",
    trace: "retain-on-failure",
    video: "retain-on-failure",
  },
});
