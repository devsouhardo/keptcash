import { expect, test, type Page } from "@playwright/test";
import { API_URL } from "../helpers/env";
import { authedContext } from "../helpers/session";

type SyncHealth = {
  counts?: Record<string, number>;
  last_error?: string | null;
  last_run_at?: string | null;
  last_success_at?: string | null;
  last_connect_at?: string | null;
};

type IntegrationRow = {
  provider: string;
  status: string;
  last_sync_at: string | null;
  sync_health?: SyncHealth | null;
};

const STATUS_LABELS: Record<string, string> = {
  connected: "Connected",
  error: "Error",
  revoked: "Revoked",
};

const PROVIDERS = ["qbo", "gmail", "nylas"] as const;

/**
 * Reads the live GET /integrations JSON with the signed-in session's own
 * Clerk token, mirroring the token-extraction dance qbo-sync.spec.ts uses —
 * this is the "layered" half of the spec: rendered DOM is checked against
 * the same API response a real client would see, not a fixture.
 */
async function fetchIntegrations(page: Page): Promise<IntegrationRow[]> {
  await page.waitForFunction(() => {
    const w = window as unknown as { Clerk?: { session?: unknown } };
    return Boolean(w.Clerk?.session);
  });
  const token = await page.evaluate(async () => {
    const w = window as unknown as {
      Clerk?: { session?: { getToken(): Promise<string | null> } };
    };
    return (await w.Clerk?.session?.getToken()) ?? null;
  });
  expect(token, "expected a Clerk session token").toBeTruthy();

  const res = await page.request.get(`${API_URL}/integrations`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(res.ok(), await res.text()).toBe(true);
  const body = (await res.json()) as { items: IntegrationRow[] };
  return body.items;
}

test.describe("Integrations screen", () => {
  test("renders each provider's status and sync health from the live API", async ({ browser }) => {
    const context = await authedContext(browser, "admin");
    const page = await context.newPage();
    await page.goto("/");

    const items = await fetchIntegrations(page);

    await page.goto("/integrations");
    await expect(page.getByRole("heading", { name: "Integrations" })).toBeVisible();

    for (const provider of PROVIDERS) {
      const row = items.find((item) => item.provider === provider);
      const card = page.getByTestId(`integration-${provider}`);
      await expect(card).toBeVisible();

      const expectedStatus = row ? (STATUS_LABELS[row.status] ?? row.status) : "Not connected";
      await expect(page.getByTestId(`status-${provider}`)).toHaveText(expectedStatus);

      const health = row?.sync_health ?? {};

      // Errors surface VERBATIM — operators need the real message, not a rewrite.
      if (health.last_error) {
        await expect(page.getByTestId(`sync-error-${provider}`)).toHaveText(health.last_error);
      }

      if (health.counts) {
        for (const value of Object.values(health.counts)) {
          await expect(card).toContainText(String(value));
        }
      }
    }

    // Admin/manager+ must see the QBO sync trigger — this is the positive
    // half of the role gate; the staff test below proves the negative half.
    await expect(page.getByTestId("sync-now-qbo")).toBeVisible();

    await context.close();
  });

  test("a staff session does not see the QBO Sync now button", async ({ browser }) => {
    const context = await authedContext(browser, "staff");
    const page = await context.newPage();
    await page.goto("/integrations");

    await expect(page.getByRole("heading", { name: "Integrations" })).toBeVisible();
    await expect(page.getByTestId("integration-qbo")).toBeVisible();
    // Not just hidden — actually absent, since the sync API itself is manager+.
    await expect(page.getByTestId("sync-now-qbo")).toHaveCount(0);

    await context.close();
  });

  test("a manager sees the Nylas mailbox actions and the API's own error verbatim", async ({
    browser,
  }) => {
    const context = await authedContext(browser, "manager");
    const page = await context.newPage();
    await page.goto("/integrations");

    const card = page.getByTestId("integration-nylas");
    await expect(card).toBeVisible();
    await expect(page.getByTestId("nylas-connect-google")).toBeVisible();
    await expect(page.getByTestId("nylas-connect-microsoft")).toBeVisible();

    // Layered: what the API answers for this exact request is what the UI must show.
    await page.waitForFunction(() => {
      const w = window as unknown as { Clerk?: { session?: unknown } };
      return Boolean(w.Clerk?.session);
    });
    const token = await page.evaluate(async () => {
      const w = window as unknown as {
        Clerk?: { session?: { getToken(): Promise<string | null> } };
      };
      return (await w.Clerk?.session?.getToken()) ?? null;
    });
    const res = await page.request.post(`${API_URL}/integrations/nylas/agent-account`, {
      headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
      data: { local_part: "ar" },
    });
    const body = (await res.json()) as { detail?: unknown; email?: string };

    await page.getByTestId("nylas-local-part").fill("ar");
    await page.getByTestId("nylas-create-mailbox").click();
    if (res.ok()) {
      // A configured Nylas account: the card now shows the hosted mailbox.
      await expect(page.getByTestId("nylas-mailbox")).toContainText(body.email ?? "");
    } else {
      const detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
      await expect(page.getByTestId("nylas-error")).toHaveText(detail);
    }

    await context.close();
  });

  test("a staff session gets no Nylas mailbox actions", async ({ browser }) => {
    const context = await authedContext(browser, "staff");
    const page = await context.newPage();
    await page.goto("/integrations");

    await expect(page.getByTestId("integration-nylas")).toBeVisible();
    await expect(page.getByTestId("nylas-actions")).toHaveCount(0);

    await context.close();
  });

  test("shows a visible confirmation when the OAuth callback lands with ?connected=qbo", async ({
    browser,
  }) => {
    const context = await authedContext(browser, "admin");
    const page = await context.newPage();
    await page.goto("/integrations?connected=qbo");

    await expect(page.getByTestId("oauth-confirmation")).toBeVisible();
    await expect(page.getByTestId("oauth-confirmation")).toContainText("QuickBooks");

    await context.close();
  });
});
