import { rmSync } from "node:fs";
import path from "node:path";
import { clerkSetup } from "@clerk/testing/playwright";

// Needs CLERK_SECRET_KEY + NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY in env (Doppler
// project `keptcash`, or .env — see docs/SETUP.md).
export default async function globalSetup(): Promise<void> {
  await clerkSetup();
  // Force one real sign-in per role per run: drop any storageState left over
  // from a previous run, which may hold an expired/revoked session.
  rmSync(path.join(__dirname, ".auth"), { recursive: true, force: true });
}
