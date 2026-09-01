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
    const detail = await response.text();
    throw new ApiError(response.status, detail || `FastAPI request failed (${response.status})`);
  }

  return (await response.json()) as T;
}
