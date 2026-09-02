export type ApiTokenGetter = () => Promise<string | null>;

const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_URL ?? process.env.API_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

/**
 * The API's global MFA policy signal (backend/app/auth.py's `_enforce_mfa_policy`):
 * a 403 with `detail = {code: "mfa_required", deadline: <iso>}` once a user is past
 * their tenant's grace window. Every caller of `apiFetch` gets this typed instead of
 * a generic `ApiError` so the app can surface the deadline without re-parsing detail.
 */
export class MfaRequiredError extends ApiError {
  readonly deadline: string;

  constructor(deadline: string) {
    super(403, "Two-factor authentication is required");
    this.name = "MfaRequiredError";
    this.deadline = deadline;
  }
}

function mfaRequiredDeadline(detail: unknown): string | null {
  if (
    typeof detail === "object" &&
    detail !== null &&
    (detail as Record<string, unknown>).code === "mfa_required" &&
    typeof (detail as Record<string, unknown>).deadline === "string"
  ) {
    return (detail as Record<string, unknown>).deadline as string;
  }
  return null;
}

/** Fetch a JSON response from FastAPI with the current Clerk session token. */
export async function apiFetch<T>(
  path: string,
  getToken: ApiTokenGetter,
  init?: RequestInit,
): Promise<T> {
  const token = await getToken();
  const headers = new Headers(init?.headers);
  headers.set("Accept", "application/json");
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const response = await fetch(new URL(path, API_BASE_URL), {
    ...init,
    headers,
    cache: "no-store",
  });

  if (!response.ok) {
    if (response.status === 403) {
      const body = (await response.clone().json().catch(() => null)) as { detail?: unknown } | null;
      const deadline = mfaRequiredDeadline(body?.detail);
      if (deadline) {
        throw new MfaRequiredError(deadline);
      }
    }
    const detail = await response.text();
    throw new ApiError(response.status, detail || `FastAPI request failed (${response.status})`);
  }

  return (await response.json()) as T;
}
