"use server";

import { auth } from "@clerk/nextjs/server";
import { ApiError } from "@/lib/api";
import { serverApiFetch } from "@/lib/api-server";

export type FlagDisputeResult = { ok: true; state: string } | { ok: false; error: string };

/**
 * Runs server-side for the same reason disputes/actions.ts does: no CORS
 * layer on the API, and the Clerk token never needs to reach the browser.
 */
export async function flagDispute(
  caseId: string,
  payload: { reason_claimed: string },
): Promise<FlagDisputeResult> {
  const { getToken } = await auth();
  try {
    const result = await serverApiFetch<{ state: string }>(
      `/cases/${caseId}/flag-dispute`,
      getToken,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
    );
    return { ok: true, state: result.state };
  } catch (err) {
    if (err instanceof ApiError) {
      return { ok: false, error: `${err.status} ${err.message}` };
    }
    return { ok: false, error: err instanceof Error ? err.message : String(err) };
  }
}
