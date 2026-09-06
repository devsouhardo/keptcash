"use server";

import { auth } from "@clerk/nextjs/server";
import { ApiError } from "@/lib/api";
import { serverApiFetch } from "@/lib/api-server";

export type MatchResult =
  | { ok: true; balance_cents: number; case: { id: string; state: string } | null }
  | { ok: false; error: string };

/** The API's error body is `{detail: string | object}`; show `detail` verbatim. */
function detailOf(message: string): string {
  try {
    const { detail } = JSON.parse(message) as { detail?: unknown };
    if (detail === undefined) return message;
    return typeof detail === "string" ? detail : JSON.stringify(detail);
  } catch {
    return message;
  }
}

/**
 * Server action rather than a browser fetch: the API has no CORS layer and this
 * keeps the Clerk token server-side (same reasoning as approvals/actions.ts).
 * The caller mints one Idempotency-Key per click so a retry cannot match twice.
 */
export async function matchPayment(
  paymentId: string,
  invoiceId: string,
  idempotencyKey: string,
): Promise<MatchResult> {
  const { getToken } = await auth();
  try {
    const result = await serverApiFetch<{
      balance_cents: number;
      case: { id: string; state: string } | null;
    }>(`/payments/${paymentId}/match`, getToken, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify({ invoice_id: invoiceId }),
    });
    return { ok: true, balance_cents: result.balance_cents, case: result.case };
  } catch (err) {
    if (err instanceof ApiError) {
      return { ok: false, error: `${err.status} ${detailOf(err.message)}` };
    }
    return { ok: false, error: err instanceof Error ? err.message : String(err) };
  }
}
