import { expect, test } from "../helpers/test";
import { api, apiRequest, signedIn, type Signed } from "../helpers/api";
import { authedContext } from "../helpers/session";

/**
 * Integrations screen (#14, #140): per-provider status and sync health from
 * the live API, the role-gated controls, and the connect flows up to the
 * human-only consent screen — the app hands the browser to the REAL
 * QuickBooks / Google / Nylas authorization page with a state it minted.
 */

type SyncHealth = {
  counts?: Record<string, number>;
  last_error?: string | null;
  last_run_at?: string | null;
  last_success_at?: string | null;
  last_connect_at?: string | null;
  email?: string | null;
};
type IntegrationRow = { provider: string; status: string; last_sync_at: string | null; sync_health?: SyncHealth | null };

const STATUS_LABELS: Record<string, string> = { connected: "Connected", error: "Error", revoked: "Revoked" };
const PROVIDERS = ["qbo", "gmail", "nylas"] as const;

test.describe("Integrations screen", () => {
  test("renders each provider's status and sync health from the live API", async ({ browser }) => {
    const s = await signedIn(browser, "admin");
    const { items } = await api<{ items: IntegrationRow[] }>(s.page, "/integrations");
    await s.page.goto("/integrations");
    await expect(s.page.getByRole("heading", { name: "Integrations" })).toBeVisible();

    for (const provider of PROVIDERS) {
      const row = items.find((item) => item.provider === provider);
      const card = s.page.getByTestId(`integration-${provider}`);
      await expect(card).toBeVisible();
      const expectedStatus = row ? (STATUS_LABELS[row.status] ?? row.status) : "Not connected";
      await expect(s.page.getByTestId(`status-${provider}`)).toHaveText(expectedStatus);
      await expect(s.page.getByTestId(`last-sync-${provider}`)).toContainText(row?.last_sync_at ? "ago" : "Never");
      const health = row?.sync_health ?? {};
      // Errors surface VERBATIM — operators need the real message, not a rewrite.
      if (health.last_error) await expect(s.page.getByTestId(`sync-error-${provider}`)).toHaveText(health.last_error);
      else await expect(s.page.getByTestId(`sync-error-${provider}`)).toHaveCount(0);
      if (health.counts) for (const value of Object.values(health.counts)) await expect(card).toContainText(String(value));
      if (provider === "nylas" && health.email) await expect(s.page.getByTestId("nylas-mailbox")).toContainText(health.email);
    }
    await expect(s.page.getByTestId("sync-now-qbo")).toBeVisible();
    await s.context.close();
  });

  test("a staff session sees no Sync now button and no mailbox actions", async ({ browser }) => {
    const context = await authedContext(browser, "staff");
    const page = await context.newPage();
    await page.goto("/integrations");
    await expect(page.getByRole("heading", { name: "Integrations" })).toBeVisible();
    await expect(page.getByTestId("integration-qbo")).toBeVisible();
    await expect(page.getByTestId("sync-now-qbo")).toHaveCount(0);
    await expect(page.getByTestId("nylas-actions")).toHaveCount(0);
    await context.close();
  });

  test("Sync now as a manager queues a real sync and the card reports the run", async ({ browser }) => {
    const s = await signedIn(browser, "manager");
    const { items } = await api<{ items: IntegrationRow[] }>(s.page, "/integrations");
    const qbo = items.find((i) => i.provider === "qbo");
    await s.page.goto("/integrations");
    await s.page.getByTestId("sync-now-qbo").click();
    if (qbo?.status === "connected") {
      await expect(s.page.getByRole("status")).toHaveText("Sync queued.");
    } else {
      await expect(s.page.getByRole("status")).toHaveText("QuickBooks is not connected.");
    }
    await s.context.close();
  });

  test("Connect hands an admin to the provider's real consent screen with a minted state; staff is refused", async ({ browser }) => {
    test.setTimeout(180_000); // two real hand-offs to Intuit and Google
    const admin = await signedIn(browser, "admin");
    const page = admin.page;
    for (const [provider, host] of [
      ["qbo", /intuit\.com/],
      ["gmail", /accounts\.google\.com/],
    ] as const) {
      await page.goto("/integrations"); // back in the app first: the token helper needs Clerk on the page
      const minted = await (await apiRequest(page, "POST", `/integrations/${provider}/connect`)).json();
      expect(minted.authorize_url).toMatch(host);
      expect(minted.state).toBeTruthy();
      await page.getByTestId(`connect-${provider}`).click();
      // The provider's consent page is theirs; reaching it is the proof, not its load event.
      await page.waitForURL(host, { timeout: 30_000, waitUntil: "commit" });
    }
    await admin.context.close();

    const staff = await signedIn(browser, "staff");
    await staff.page.goto("/integrations");
    await staff.page.getByTestId("connect-qbo").click();
    await expect(staff.page.getByRole("alert")).toBeVisible();
    await expect(staff.page).toHaveURL(/\/integrations$/);
    expect((await apiRequest(staff.page, "POST", "/integrations/qbo/connect")).status()).toBe(403);
    await staff.context.close();
  });

  test("a manager's Nylas actions: hosted OAuth hands off to Nylas; creating the hosted mailbox shows the API's own answer verbatim", async ({ browser }) => {
    const s = await signedIn(browser, "manager");
    const { page } = s;
    await page.goto("/integrations");
    await expect(page.getByTestId("nylas-connect-google")).toBeVisible();
    await expect(page.getByTestId("nylas-connect-microsoft")).toBeVisible();

    const connect = await apiRequest(page, "POST", "/integrations/nylas/connect", { provider: "google" });
    if (connect.ok()) {
      expect((await connect.json()).authorize_url).toMatch(/nylas\.com\/v3\/connect\/auth/);
      await page.getByTestId("nylas-connect-google").click();
      await page.waitForURL(/nylas\.com|accounts\.google\.com/, { timeout: 30_000, waitUntil: "commit" });
      await page.goto("/integrations");
    } else {
      await page.getByTestId("nylas-connect-google").click();
      await expect(page.getByTestId("nylas-error")).toContainText((await connect.json()).detail);
    }

    // Layered: what the API answers for this exact request is what the UI must show.
    const res = await apiRequest(page, "POST", "/integrations/nylas/agent-account", { local_part: "ar" });
    const body = (await res.json()) as { detail?: unknown; email?: string };
    await page.getByTestId("nylas-local-part").fill("ar");
    await page.getByTestId("nylas-create-mailbox").click();
    if (res.ok()) {
      await expect(page.getByTestId("nylas-mailbox")).toContainText(body.email ?? "");
      await expect(page.getByTestId("status-nylas")).toHaveText("Connected");
    } else {
      const detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
      await expect(page.getByTestId("nylas-error")).toHaveText(detail);
    }
    // The form refuses a mailbox name the API would reject (its `pattern` must be
    // a valid HTML pattern — browsers compile it with the `v` flag and silently
    // drop an invalid one, which makes every value "valid").
    await page.getByTestId("nylas-local-part").fill("Not Valid!");
    await page.getByTestId("nylas-create-mailbox").click();
    expect(await page.getByTestId("nylas-local-part").evaluate((el) => (el as HTMLInputElement).validity.valid)).toBe(false);
    expect((await apiRequest(page, "POST", "/integrations/nylas/agent-account", { local_part: "Not Valid!" })).status()).toBe(422);
    await s.context.close();
  });

  test("shows a visible confirmation when the OAuth callback lands with ?connected=<provider>", async ({ browser }) => {
    const context = await authedContext(browser, "admin");
    const page = await context.newPage();
    for (const [provider, label] of [["qbo", "QuickBooks"], ["gmail", "Gmail"], ["nylas", "Mailbox via Nylas"]]) {
      await page.goto(`/integrations?connected=${provider}`);
      await expect(page.getByTestId("oauth-confirmation")).toContainText(`${label} connected successfully.`);
    }
    await context.close();
  });
});
