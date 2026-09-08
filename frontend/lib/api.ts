export type ApiTokenGetter = () => Promise<string | null>;

// Server: straight to FastAPI. Browser: same origin — next.config.ts rewrites
// /api/* to the API, so one public host serves both and CORS never applies.
const API_BASE_URL =
  typeof window === "undefined"
    ? (process.env.API_URL ?? "http://localhost:8000")
    : `${window.location.origin}/api`;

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

  // Plain concatenation on purpose: `new URL("/cases", origin + "/api")` would
  // drop the "/api" prefix and hit a Next page instead of the API.
  const response = await fetch(`${API_BASE_URL}${path}`, {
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
