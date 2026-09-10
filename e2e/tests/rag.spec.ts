import { expect, test } from "../helpers/test";
import { api, signedIn, type Signed } from "../helpers/api";
import { sql } from "../helpers/db";
import { Seed } from "../helpers/seed";

/**
 * The RAG layer (planning pack §2.1), live: a document row is chunked and
 * embedded by the pgai vectorizer (Gemini embeddings), and the dispute
 * screen's prepared context retrieves it for the right tenant. Needs
 * GEMINI_API_KEY; the vectorizer worker runs with the db (docker compose).
 */

let s: Signed;
let seed: Seed;

test.describe("documents → chunks → retrieval", () => {
  test.beforeAll(async ({ browser }) => {
    test.skip(!process.env.GEMINI_API_KEY, "SKIPPED — GEMINI_API_KEY is not set (embeddings need it)");
    s = await signedIn(browser, "manager");
    seed = new Seed(s.tenantId);
  });
  test.afterAll(async () => {
    seed?.cleanup();
    await s?.context.close();
  });

  test("an uploaded PO is embedded automatically and surfaces as retrieved evidence on its customer's dispute", async () => {
    test.setTimeout(4 * 60_000);
    const { page } = s;
    const customer = seed.customer();
    const invoice = seed.invoice(customer.id, { amountCents: 8_800, dueDaysAgo: 20 });
    const caseId = seed.case(invoice.id, { state: "DISPUTED" });
    const disputeId = seed.dispute(caseId, `${seed.stamp}: the PO only covered 40 units, invoice bills 44`);
    const marker = `PO-${seed.stamp.toUpperCase()}`;
    const docId = sql(
      `insert into documents (tenant_id, customer_id, case_id, source, doc_type, filename, content)
       values ('${s.tenantId}', '${customer.id}', '${caseId}', 'upload', 'purchase_order', '${marker}.pdf',
               'Purchase order ${marker}: 40 units of widget at 2.00 each, total 80.00, net 30 terms, ship to ${customer.name}.')
       returning id`,
    );

    // pgai's vectorizer picks the row up from its queue and writes chunks with embeddings.
    await expect
      .poll(() => Number(sql(`select count(*) from document_chunks where document_id = '${docId}'`)), {
        timeout: 3 * 60_000,
        intervals: [1_000],
        message: `waiting for the vectorizer (scripts/dev-local.sh logs vectorizer); pending: ${sql("select coalesce(sum(pending_items),0) from ai.vectorizer_status")}`,
      })
      .toBeGreaterThan(0);

    const detail = await api<{ context: { retrieved_documents: Array<{ document_id: string; content: string }> } }>(page, `/disputes/${disputeId}`);
    const hit = detail.context.retrieved_documents.find((d) => d.document_id === docId);
    expect(hit, "the seeded PO must be retrieved for its own customer's dispute").toBeTruthy();
    expect(hit!.content).toContain("40 units");

    await page.goto(`/disputes?dispute=${disputeId}`);
    await expect(page.getByTestId("side-by-side")).toContainText("40 units");
  });
});
