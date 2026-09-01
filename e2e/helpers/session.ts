import { existsSync, mkdirSync, rmSync } from "node:fs";
import path from "node:path";
import type { Browser, BrowserContext } from "@playwright/test";
import { setupClerkTestingToken } from "@clerk/testing/playwright";

/**
 * Session helper: signs in ONCE per role per run through the real Clerk UI
 * flow, saves storageState under e2e/.auth/, and returns contexts built from
 * it — so only the auth spec pays the real-login tax. Never a cookie/token
 * bypass.
 */
export type Role = "staff" | "manager" | "admin";

// Matches backend/app/seed_dev.py DEV_USERS; all three share SEED_ADMIN_PASSWORD.
const SEED_EMAILS: Record<Role, string> = {
  staff: "staff@dev.example.com",
  manager: "manager@dev.example.com",
  admin: "admin@dev.example.com",
};

const AUTH_DIR = path.join(__dirname, "..", ".auth");
const WEB_URL = process.env.WEB_URL ?? "http://localhost:3000";

function seedPassword(): string {
  const value = process.env.SEED_ADMIN_PASSWORD;
  if (!value) {
    throw new Error(
      "authedContext: SEED_ADMIN_PASSWORD is required (the seeded users' shared password; see docs/TESTING.md)",
    );
  }
  return value;
}

function authStatePath(role: Role): string {
  return path.join(AUTH_DIR, `${role}.json`);
}

// Playwright test files run in separate worker processes, so an in-memory
// map alone can't stop two workers both signing in for the same role. An
// fs directory lock (mkdir is atomic) makes the "once per role per run"
// guarantee hold across processes; the in-memory map below only saves
// redundant work within a single worker.
async function withLock<T>(lockDir: string, fn: () => Promise<T>): Promise<T> {
  mkdirSync(path.dirname(lockDir), { recursive: true });
  for (;;) {
    try {
      mkdirSync(lockDir);
      break;
    } catch (err) {
      if ((err as NodeJS.ErrnoException).code !== "EEXIST") throw err;
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
  }
  try {
    return await fn();
  } finally {
    rmSync(lockDir, { recursive: true, force: true });
  }
}

async function signIn(browser: Browser, role: Role): Promise<void> {
  const context = await browser.newContext({ baseURL: WEB_URL });
  const page = await context.newPage();
  await setupClerkTestingToken({ page });

  await page.goto("/sign-in");
  await page.getByLabel("Email address", { exact: true }).fill(SEED_EMAILS[role]);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await page.getByLabel("Password", { exact: true }).fill(seedPassword());
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await page.waitForURL(`${WEB_URL}/`);

  mkdirSync(AUTH_DIR, { recursive: true });
  await context.storageState({ path: authStatePath(role) });
  await context.close();
}

const inFlight = new Map<Role, Promise<void>>();

export async function authedContext(browser: Browser, role: Role = "admin"): Promise<BrowserContext> {
  const statePath = authStatePath(role);
  if (!existsSync(statePath)) {
    let pending = inFlight.get(role);
    if (!pending) {
      pending = withLock(`${statePath}.lock`, async () => {
        if (!existsSync(statePath)) await signIn(browser, role);
      });
      inFlight.set(role, pending);
    }
    await pending;
  }
  return browser.newContext({ storageState: statePath, baseURL: WEB_URL });
}
