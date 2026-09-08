import { expect, test } from "../helpers/test";
import { api, signedIn, type Signed } from "../helpers/api";
import { API_URL } from "../helpers/env";
import { sql } from "../helpers/db";

/**
 * Every service the product depends on, checked the way an operator would
 * before trusting a demo: the api and its database, the worker and each of
 * its recurring loops, the vectorizer schema, and — where this environment
 * has the credentials (Doppler `keptcash`) — the connected QuickBooks, Gmail
 * and Nylas mailboxes and the LLM. A red here means a service is down or
 * misconfigured, before any user flow could be blamed for it.
 */

type Integration = {
  provider: string;
  status: string;
  last_sync_at: string | null;
  sync_health: { last_error?: string | null; last_success_at?: string | null; email?: string | null } | null;
};

// Mirrors backend/app/worker.py RECURRING (kind → minutes).
const RECURRING: Record<string, number> = {
  qbo_sync: 5,
  open_cases: 10,
  scan_bounces: 10,
  gmail_poll: 2,
  nylas_poll: 2,
  watch_promises: 24 * 60,
  run_cadence: 60,
  match_payments: 5,
};

let s: Signed;

test.describe("services", () => {
  test.beforeAll(async ({ browser }) => {
    s = await signedIn(browser, "admin");
  });
  test.afterAll(async () => {
    await s.context.close();
  });

  test("api is healthy and can reach the database", async ({ request }) => {
    const res = await request.get(`${API_URL}/healthz`);
    expect(res.status()).toBe(200);
    expect(await res.json()).toEqual({ ok: true, db: "up" });
  });

  test("the worker is alive and every recurring loop is scheduled and keeping up", async () => {
    const rows = sql(
      `select kind, status, extract(epoch from (now() - run_at))::int
       from jobs where kind = any(array['${Object.keys(RECURRING).join("','")}'])
         and status in ('queued', 'running') and tenant_id = '${s.tenantId}'`,
    )
      .split("\n")
      .filter(Boolean)
      .map((line) => line.split("|"));
    const byKind = new Map(rows.map(([kind, status, overdueSeconds]) => [kind, { status, overdueSeconds: Number(overdueSeconds) }]));
    for (const [kind, minutes] of Object.entries(RECURRING)) {
      if (kind === "qbo_sync" && !(await qboConnected())) continue; // only scheduled once QBO is connected
      const job = byKind.get(kind);
      expect(job, `recurring job ${kind} must have a queued/running row — is the worker running? (scripts/dev-local.sh logs worker)`).toBeTruthy();
      // A job due more than two minutes ago that nobody claimed means the worker stopped polling.
      expect(job!.overdueSeconds, `${kind} is ${job!.overdueSeconds}s overdue (interval ${minutes}m); the worker is not keeping up`).toBeLessThan(120);
    }
    // Permanent failures are audited, and the suite owns none of them right now.
    const stuck = sql(`select count(*) from jobs where status = 'running' and claimed_at < now() - interval '10 minutes'`);
    expect(Number(stuck), "jobs stuck in 'running' for >10 min").toBe(0);
  });

  test("the pgai vectorizer schema is installed and its queue is not backing up", async () => {
    const status = sql("select coalesce(sum(pending_items), 0) from ai.vectorizer_status");
    expect(Number(status)).toBeLessThan(100);
  });

  test("connected data sources report healthy (QuickBooks, Gmail, Nylas), per this environment's credentials", async () => {
    const { items } = await api<{ items: Integration[] }>(s.page, "/integrations");
    const byProvider = new Map(items.map((i) => [i.provider, i]));
    const expectConnected = (provider: string) => {
      const row = byProvider.get(provider);
      expect(row, `${provider} must be connected for the dev tenant (scripts/dev-local.sh connect-sandbox)`).toBeTruthy();
      expect(row!.status, `${provider} status`).toBe("connected");
      expect(row!.sync_health?.last_error ?? null, `${provider} last_error`).toBeNull();
    };
    if (process.env.E2E_QBO_SANDBOX_REALM_ID) {
      expectConnected("qbo");
      const last = byProvider.get("qbo")!.sync_health?.last_success_at;
      expect(last, "QBO has synced at least once").toBeTruthy();
      // qbo_sync runs every 5 minutes; a success older than 20 means the loop is broken.
      expect(Date.now() - Date.parse(last!)).toBeLessThan(20 * 60_000);
    }
    if (process.env.E2E_GMAIL_TEST_ADDRESS) expectConnected("gmail");
    // Nylas mailboxes are created per tenant by a manager (hosted grants are capped),
    // so one is required only where a tenant has started using Nylas at all.
    if (process.env.NYLAS_API_KEY && byProvider.has("nylas")) {
      expectConnected("nylas");
      expect(byProvider.get("nylas")!.sync_health?.email).toContain("@");
    }
    await s.page.goto("/integrations");
    for (const provider of ["qbo", "gmail", "nylas"]) {
      if (byProvider.get(provider)?.status === "connected") {
        await expect(s.page.getByTestId(`status-${provider}`)).toHaveText("Connected");
        await expect(s.page.getByTestId(`sync-error-${provider}`)).toHaveCount(0);
      }
    }
  });

  test("the LLM the engine drafts and classifies with answers a real call (Gemini via GEMINI_API_KEY)", async ({ request }) => {
    const key = process.env.GEMINI_API_KEY;
    test.skip(!key, "SKIPPED — GEMINI_API_KEY is not set in this environment (Doppler keptcash)");
    const model = process.env.LLM_MODEL_CLASSIFY || "gemini-2.5-flash-lite";
    const res = await request.post(
      `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent?key=${key}`,
      { data: { contents: [{ parts: [{ text: "Reply with the single word OK." }] }] } },
    );
    const body = await res.text();
    expect(res.status(), `Gemini ${model} refused the engine's call: ${body.slice(0, 300)}`).toBe(200);
  });

  test("the Nylas API accepts this application's key and the tenant's hosted mailbox grant exists", async ({ request }) => {
    const key = process.env.NYLAS_API_KEY;
    test.skip(!key, "SKIPPED — NYLAS_API_KEY is not set in this environment");
    const base = (process.env.NYLAS_API_URI || "https://api.us.nylas.com").replace(/\/$/, "");
    const res = await request.get(`${base}/v3/grants?limit=50`, { headers: { Authorization: `Bearer ${key}` } });
    expect(res.status(), await res.text()).toBe(200);
    const grants = ((await res.json()) as { data: Array<{ email: string; grant_status: string }> }).data;
    const { items } = await api<{ items: Integration[] }>(s.page, "/integrations");
    const email = items.find((i) => i.provider === "nylas")?.sync_health?.email;
    if (email) {
      const grant = grants.find((g) => g.email === email);
      expect(grant, `the tenant's Nylas mailbox ${email} must exist on the Nylas side`).toBeTruthy();
      expect(grant!.grant_status).toBe("valid");
    }
  });
});

async function qboConnected(): Promise<boolean> {
  const { items } = await api<{ items: Integration[] }>(s.page, "/integrations");
  return items.some((i) => i.provider === "qbo" && i.status === "connected");
}
