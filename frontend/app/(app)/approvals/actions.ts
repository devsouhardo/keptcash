"use server";

import { auth } from "@clerk/nextjs/server";
import { ApiError } from "@/lib/api";
import { serverApiFetch } from "@/lib/api-server";

export type Decision =
  | { ok: true; state: string; decision: "approved" | "rejected" }
  | { ok: false; error: string };

/**
 * The approve/reject calls run as a server action rather than a browser fetch:
 * the API has no CORS layer (browser → :8000 with an Authorization header is
 * preflighted and refused), and this keeps the Clerk token server-side. The
 * API error body is returned verbatim so the editor can show it.
 */
export async function decideDraft(
  caseId: string,
  action: "approve-send" | "reject-draft",
  payload: { edited_draft?: string; reason?: string },
  idempotencyKey: string,
): Promise<Decision> {
  const { getToken } = await auth();
  try {
    const result = await serverApiFetch<{ state: string; decision: "approved" | "rejected" }>(
      `/cases/${caseId}/${action}`,
      getToken,
      {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
        body: JSON.stringify(payload),
      },
    );
    return { ok: true, state: result.state, decision: result.decision };
  } catch (err) {
    if (err instanceof ApiError) {
      return { ok: false, error: `${err.status} ${err.message}` };
    }
    return { ok: false, error: err instanceof Error ? err.message : String(err) };
  }
}
