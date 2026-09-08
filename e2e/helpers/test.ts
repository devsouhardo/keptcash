import { test as base, expect, type BrowserContext, type Page } from "@playwright/test";

/**
 * The suite's `test`: every spec imports it from here instead of
 * @playwright/test so one auto-fixture can hold the line the suite promises —
 * a green run means the site produced NO server error and NO uncaught browser
 * error while a real user drove it.
 *
 * Every page the built-in `page` fixture opens, and every context
 * `authedContext` mints, is watched: a 5xx from web or api, or an uncaught
 * exception in the page, fails the test that caused it with the URL and
 * status. Intentional 4xx probes (a 404 page, a 409 shown verbatim) are the
 * product working as designed and are asserted by the specs themselves.
 */

export type Incident = { kind: "5xx" | "pageerror"; detail: string };
const incidents: Incident[] = [];

export function watchPage(page: Page): void {
  page.on("response", (response) => {
    if (response.status() >= 500) {
      incidents.push({ kind: "5xx", detail: `${response.status()} ${response.request().method()} ${response.url()}` });
    }
  });
  page.on("pageerror", (error) => {
    incidents.push({ kind: "pageerror", detail: `${error.name}: ${error.message}` });
  });
}

export function watchContext(context: BrowserContext): void {
  context.on("page", watchPage);
}

export const test = base.extend<{ noServerErrors: void }>({
  noServerErrors: [
    async ({ page }, use, testInfo) => {
      // Not cleared here on purpose: anything a beforeAll sign-in tripped is
      // attributed to the first test rather than dropped.
      watchPage(page);
      await use();
      if (incidents.length > 0) {
        const lines = incidents.map((i) => `  - [${i.kind}] ${i.detail}`).join("\n");
        incidents.length = 0;
        throw new Error(`the site failed while "${testInfo.title}" ran — this is the suite's own gate:\n${lines}`);
      }
    },
    { auto: true },
  ],
});

export { expect };
