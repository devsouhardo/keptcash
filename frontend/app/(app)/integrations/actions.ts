"use server";

import { auth } from "@clerk/nextjs/server";
import { ApiError } from "@/lib/api";
import { serverApiFetch } from "@/lib/api-server";

export type NylasResult<T> = { ok: true; value: T } | { ok: false; error: string };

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

async function post<T>(path: string, body: object): Promise<NylasResult<T>> {
  const { getToken } = await auth();
  try {
    const value = await serverApiFetch<T>(path, getToken, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    return { ok: true, value };
  } catch (err) {
    if (err instanceof ApiError) return { ok: false, error: detailOf(err.message) };
    return { ok: false, error: err instanceof Error ? err.message : String(err) };
  }
}

/**
 * Server actions rather than browser fetches: the API has no CORS layer and
 * this keeps the Clerk token server-side (same reasoning as payments/actions.ts).
 */
export async function startNylasConnect(provider: "google" | "microsoft") {
  return post<{ authorize_url: string }>("/integrations/nylas/connect", { provider });
}

export async function createNylasAgentAccount(localPart: string) {
  return post<{ email: string }>("/integrations/nylas/agent-account", { local_part: localPart });
}
