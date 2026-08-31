import type { Browser, BrowserContext } from "@playwright/test";

/**
 * Session helper: mints an authenticated browser context ONCE per run and
 * reuses the saved storage state, so only the dedicated auth spec pays the
 * real-login tax.
 *
 * Auth does not exist yet (issue: "backend auth: login + session"). The auth
 * issue MUST implement this helper (real login flow -> storageState saved to
 * e2e/.auth/state.json) and un-skip the specs that depend on it. Until then it
 * throws so no spec can silently fake a session.
 */
export async function authedContext(_browser: Browser): Promise<BrowserContext> {
  throw new Error(
    "authedContext: auth is not built yet. Implement in the auth issue " +
      "(real login -> storageState), never a cookie/token bypass.",
  );
}
