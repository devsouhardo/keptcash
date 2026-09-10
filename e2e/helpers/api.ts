import { expect, type APIResponse, type Browser, type BrowserContext, type Page } from "@playwright/test";
import { API_URL } from "./env";
import { authedSession, clerkToken, type Role } from "./session";

/**
 * The API half of every layered assertion: what the screen shows is checked
 * against what the API returns for the same signed-in session.
 *
 * Every call mints a FRESH Clerk token. A session token lives ~60s and specs
 * poll the worker for minutes, so a token captured once at the top of a test
 * expires mid-poll on any real run.
 */

/** Independent of frontend/lib/money.ts on purpose: a layered check must
 * catch a bug in that util, not launder it through a shared function. */
export function usd(cents: number): string {
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(cents / 100);
}

export function isoDate(daysFromToday: number): string {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() + daysFromToday);
  return d.toISOString().slice(0, 10);
}

export async function apiRequest(
  page: Page,
  method: "GET" | "POST",
  path: string,
  body?: unknown,
  headers: Record<string, string> = {},
): Promise<APIResponse> {
  const token = await clerkToken(page);
  return page.request.fetch(`${API_URL}${path}`, {
    method,
    headers: {
      Authorization: `Bearer ${token}`,
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      ...headers,
    },
    data: body === undefined ? undefined : JSON.stringify(body),
  });
}

export async function api<T>(page: Page, path: string): Promise<T> {
  const res = await apiRequest(page, "GET", path);
  expect(res.ok(), `GET ${path}: ${res.status()} ${await res.text()}`).toBe(true);
  return (await res.json()) as T;
}

export async function apiPost<T>(
  page: Page,
  path: string,
  body: unknown,
  headers: Record<string, string> = {},
): Promise<T> {
  const res = await apiRequest(page, "POST", path, body, headers);
  expect(res.ok(), `POST ${path}: ${res.status()} ${await res.text()}`).toBe(true);
  return (await res.json()) as T;
}

/** Shapes the specs read back; kept minimal and structural on purpose. */
export type CaseDetail = {
  id: string;
  state: string;
  blocker_type: string | null;
  blocker_confidence: number | null;
  evidence: Array<{ entity: string; id: string; field: string; note: string }>;
  break_count: number;
  days_overdue: number;
  invoice: { id: string; number: string; amount_cents: number; balance_cents: number; due_date: string };
  customer: { id: string; name: string };
  draft: {
    communication_id: string;
    draft_body: string;
    sent_body: string | null;
    reject_reason: string | null;
  } | null;
};

export type AuditItem = {
  id: number;
  actor_type: string;
  action: string;
  entity_type: string;
  entity_id: string;
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
  at: string;
};

/** Oldest-first audit trail of one entity (the API pages newest-first). */
export async function auditFor(page: Page, entityType: string, entityId: string): Promise<AuditItem[]> {
  const { items } = await api<{ items: AuditItem[] }>(
    page,
    `/audit?entity_type=${entityType}&entity_id=${entityId}&limit=100`,
  );
  return items.reverse();
}

export type Signed = { context: BrowserContext; page: Page; tenantId: string; userId: string };

/** A signed-in page plus the tenant/user the API resolves for it — never a hardcoded id. */
export async function signedIn(browser: Browser, role: Role = "staff"): Promise<Signed> {
  // authedSession's warm-up page is already on "/" with Clerk hydrated and the
  // cookie refreshed; a second render of the same screen bought nothing.
  const { context, page } = await authedSession(browser, role);
  const me = await api<{ tenant_id: string; user_id: string }>(page, "/me");
  return { context, page, tenantId: me.tenant_id, userId: me.user_id };
}
