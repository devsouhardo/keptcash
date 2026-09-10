import { existsSync, mkdirSync, rmSync } from "node:fs";
import path from "node:path";
import { expect, type Browser, type BrowserContext, type Page } from "@playwright/test";
import { setupClerkTestingToken } from "@clerk/testing/playwright";
import { Secret, TOTP } from "otpauth";
import { watchContext } from "./test";

/**
 * Session helper: signs in ONCE per role per run through the real Clerk UI
 * flow, saves storageState under e2e/.auth/, and returns contexts built from
 * it — so only the auth spec pays the real-login tax. Never a cookie/token
 * bypass. Since #47, that includes a real TOTP challenge: the seeded users
 * are MFA-enrolled here (see ensureTotpEnrolled below) and signIn() computes
 * the current code from the same secret rather than skipping the prompt.
 */
export type Role = "staff" | "manager" | "admin";

/**
 * THE test accounts, hardcoded once. They match backend/app/seed_dev.py
 * (`scripts/dev-local.sh seed` creates them in the Clerk dev instance and
 * mirrors them locally); all share one password and, once enrolled by this
 * helper, one TOTP secret — both below, both overridable from env.
 *
 *   staff    — the AR daily driver: works the queue, approves sends, matches payments
 *   manager  — plus disputes, audit log, QBO sync trigger, mailbox actions
 *   admin    — everything manager can (production Clerk has no manager tier)
 *   expired  — an UNENROLLED staff user already past the MFA grace window;
 *              never signed in through authedContext, only by mfa.spec.ts
 */
export const ROLES: readonly Role[] = ["staff", "manager", "admin"];
export const ACCOUNTS = {
  staff: "staff@dev.example.com",
  manager: "manager@dev.example.com",
  admin: "admin@dev.example.com",
  expired: "mfa-expired@dev.example.com",
  // The Clerk DEV instance's seeded password and the base32 TOTP secret the
  // suite enrolls on the three role users (Doppler keptcash/dev holds the same
  // values; env overrides these so CI and a rotated instance still work).
  password: process.env.SEED_ADMIN_PASSWORD || "dev-password-change-me",
  totpSecret: process.env.E2E_TOTP_SECRET || "YGNLRTO74P2O5ZJ2QD7VBQQ5CK5H27XM",
} as const;
const SEED_EMAILS: Record<Role, string> = ACCOUNTS;

const AUTH_DIR = path.join(__dirname, "..", ".auth");
const WEB_URL = process.env.WEB_URL ?? "http://localhost:3000";
const CLERK_API_URL = process.env.CLERK_API_URL ?? "https://api.clerk.com";

export function seedPassword(): string {
  return ACCOUNTS.password;
}

function totpSecret(): string {
  return ACCOUNTS.totpSecret;
}

/** The TOTP code for the seeded users RIGHT NOW (30s window). */
export function currentTotpCode(secret: string = totpSecret()): string {
  const totp = new TOTP({ algorithm: "SHA1", digits: 6, period: 30, secret: Secret.fromBase32(secret) });
  return totp.generate();
}

function clerkSecretKey(): string {
  const value = process.env.CLERK_SECRET_KEY;
  if (!value) {
    throw new Error("authedContext: CLERK_SECRET_KEY is required to enroll TOTP via Clerk's Backend API");
  }
  return value;
}

async function clerkApi<T>(pathname: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${CLERK_API_URL}/v1${pathname}`, {
    ...init,
    headers: {
      ...init?.headers,
      Authorization: `Bearer ${clerkSecretKey()}`,
      "Content-Type": "application/json",
    },
  });
  if (!response.ok) {
    throw new Error(`Clerk API ${pathname} failed: ${response.status} ${await response.text()}`);
  }
  return (await response.json()) as T;
}

async function clerkUserIdForEmail(email: string): Promise<string> {
  const users = await clerkApi<Array<{ id: string }>>(
    `/users?email_address=${encodeURIComponent(email)}&limit=1`,
  );
  const user = users[0];
  if (!user) {
    throw new Error(`authedContext: no Clerk user found for ${email} — has seed_dev run?`);
  }
  return user.id;
}

// Pushes E2E_TOTP_SECRET onto the seeded user's Clerk account as a KNOWN TOTP
// secret via the Backend API's update-user `totp_secret` param (confirmed
// against clerk-sdk-go's UpdateParams: `TOTPSecret *string
// json:"totp_secret,omitempty"` on PATCH /v1/users/{id}). Re-sending the same
// secret is idempotent, so this runs once per role per signIn() call, every
// suite run — no separate "already enrolled" check needed.
//
// NOT verified against a live Clerk instance in this session (no stack-bound
// execution here) — if this instance rejects or ignores totp_secret, this
// will need to fall back to Clerk's secret-generation endpoint
// (`POST /v1/users/{id}/totp`) and read the generated secret back instead of
// asserting a known one; flagged for the coordinator's serialized verification.
async function ensureTotpEnrolled(role: Role): Promise<void> {
  const clerkUserId = await clerkUserIdForEmail(SEED_EMAILS[role]);
  await clerkApi(`/users/${clerkUserId}`, {
    method: "PATCH",
    body: JSON.stringify({ totp_secret: totpSecret() }),
  });
}

function authStatePath(role: Role): string {
  return path.join(AUTH_DIR, `${role}.json`);
}

// Playwright test files run in separate worker processes, so an in-memory
// map alone can't stop two workers both signing in for the same role. An
// fs directory lock (mkdir is atomic) makes the "once per role per run"
// guarantee hold across processes; the in-memory map below dedupes only
// IN-FLIGHT sign-ins within a single worker, and is cleared as soon as one
// settles — it must never become a cache of "this role is already signed in",
// because the state file can legitimately be deleted mid-run (auth.spec.ts).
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


/**
 * Complete Clerk's second-factor step with a real code computed from
 * E2E_TOTP_SECRET — never a bypass.
 *
 * Tolerant by design: only an ENROLLED user is challenged, so specs that sign
 * in as an unenrolled user (the grace-expired fixture) must not hang here.
 * Returns whether a challenge was actually answered.
 *
 * The input's accessible name is the one Clerk's shared CodeControl component
 * gives every code-entry step; verified live against the real challenge.
 */
export async function completeTotpChallengeIfPresent(page: Page): Promise<boolean> {
  const input = page.getByRole("textbox", { name: "Enter verification code" });
  try {
    await input.waitFor({ state: "visible", timeout: 5_000 });
  } catch {
    return false;
  }
  await input.pressSequentially(currentTotpCode());
  return true;
}

async function signIn(browser: Browser, role: Role): Promise<void> {
  await ensureTotpEnrolled(role);

  const context = await browser.newContext({ baseURL: WEB_URL });
  const page = await context.newPage();
  await setupClerkTestingToken({ page });

  await page.goto("/sign-in");
  await page.getByLabel("Email address", { exact: true }).fill(SEED_EMAILS[role]);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await page.getByLabel("Password", { exact: true }).fill(seedPassword());
  await page.getByRole("button", { name: "Continue", exact: true }).click();

  await completeTotpChallengeIfPresent(page);
  await page.waitForURL(`${WEB_URL}/`);

  mkdirSync(AUTH_DIR, { recursive: true });
  await context.storageState({ path: authStatePath(role) });
  await context.close();
}

const inFlight = new Map<Role, Promise<void>>();

/**
 * A signed-in context AND the warm-up page that proved the session works: the
 * page is left on "/" with Clerk hydrated and a freshly minted `__session`
 * cookie, so a caller that wants a page gets one without paying for a second
 * render of the same screen. Callers that only want the context use
 * `authedContext` below, which closes the page.
 */
export async function authedSession(
  browser: Browser,
  role: Role = "admin",
): Promise<{ context: BrowserContext; page: Page }> {
  const statePath = authStatePath(role);
  if (!existsSync(statePath)) {
    let pending = inFlight.get(role);
    if (!pending) {
      // `.finally` matters: without it a settled promise stays in the map and
      // becomes a permanent "this role is signed in" cache. auth.spec.ts
      // deliberately deletes `.auth/staff.json` after its sign-out test (that
      // session is revoked), and the next caller would then await the stale
      // resolved promise, skip the sign-in, and hit ENOENT on storageState
      // below. Dropping the entry when it settles makes the next caller
      // re-check disk, which is the whole point of the existsSync guard.
      pending = withLock(`${statePath}.lock`, async () => {
        if (!existsSync(statePath)) await signIn(browser, role);
      }).finally(() => inFlight.delete(role));
      inFlight.set(role, pending);
    }
    await pending;
  }
  const context = await browser.newContext({ storageState: statePath, baseURL: WEB_URL });
  watchContext(context); // a 5xx or an uncaught page error anywhere in this context fails the test
  // The saved `__session` JWT lives 60s. A spec whose first server render lands
  // near that edge gets a 401 from the API (Next still honours the cookie within
  // Clerk's skew allowance; python-jose allows none), so let the client SDK
  // refresh the cookie here — before the spec drives this page or opens its own.
  const page = await context.newPage();
  await page.goto("/");
  await clerkToken(page);
  return { context, page };
}

/** Just the context, for specs that open their own page on their own screen. */
export async function authedContext(browser: Browser, role: Role = "admin"): Promise<BrowserContext> {
  const { context, page } = await authedSession(browser, role);
  await page.close();
  return context;
}

/** The current Clerk session token, minted client-side (and written to the `__session` cookie). */
export async function clerkToken(page: Page): Promise<string> {
  // Clerk hydrates client-side; the session is not on window immediately.
  await page.waitForFunction(() => {
    const w = window as unknown as { Clerk?: { session?: unknown } };
    return Boolean(w.Clerk?.session);
  });
  const token = await page.evaluate(async () => {
    const w = window as unknown as {
      Clerk?: { session?: { getToken(): Promise<string | null> } };
    };
    return (await w.Clerk?.session?.getToken()) ?? null;
  });
  expect(token, "expected a Clerk session token").toBeTruthy();
  return token as string;
}
