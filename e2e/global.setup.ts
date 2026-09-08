import { rmSync } from "node:fs";
import path from "node:path";
import { clerkSetup } from "@clerk/testing/playwright";

const API_URL = process.env.API_URL ?? "http://localhost:8000";
const WEB_URL = process.env.WEB_URL ?? "http://localhost:3000";

/** The suite never boots the app; say so loudly instead of failing 40 specs on ECONNREFUSED. */
async function requireStack(): Promise<void> {
  const probes: Array<[string, string]> = [
    [`${API_URL}/healthz`, "api"],
    [WEB_URL, "web"],
  ];
  for (const [url, name] of probes) {
    const ok = await fetch(url).then((r) => r.ok).catch(() => false);
    if (!ok) {
      throw new Error(
        `${name} is not answering at ${url}. Bring the stack up first: scripts/dev-local.sh up ` +
          "(or point API_URL / WEB_URL at a running one).",
      );
    }
  }
}

// Needs CLERK_SECRET_KEY + NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY in env (Doppler
// project `keptcash`, or .env — see docs/SETUP.md).
export default async function globalSetup(): Promise<void> {
  await requireStack();
  await clerkSetup();
  // Force one real sign-in per role per run: drop any storageState left over
  // from a previous run, which may hold an expired/revoked session.
  rmSync(path.join(__dirname, ".auth"), { recursive: true, force: true });
}
