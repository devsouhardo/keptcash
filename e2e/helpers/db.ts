import { execFileSync } from "node:child_process";

const DB_URL =
  process.env.E2E_DATABASE_URL ??
  process.env.DATABASE_URL ??
  "postgresql://app:app@localhost:5433/keptcash";

/** Run SQL against the dev database the stack serves from; returns psql's trimmed output. */
export function sql(statements: string): string {
  return execFileSync("psql", [DB_URL, "-Atq", "-v", "ON_ERROR_STOP=1", "-c", statements], {
    encoding: "utf8",
  }).trim();
}

/**
 * Remove everything a spec seeded under these customers, children first.
 * Specs that seed straight into Postgres call this from `afterAll`; leftover
 * rows change the counts and states other specs compare against the API.
 * `audit_log` is append-only and has no FK to these rows, so it stays.
 */
export function deleteSeededCustomers(customerIds: string[]): void {
  if (customerIds.length === 0) return;
  const ids = customerIds.map((id) => `'${id}'`).join(", ");
  const invoices = `select id from invoices where customer_id in (${ids})`;
  const cases = `select id from collection_cases where invoice_id in (${invoices})`;
  const runs = `select id from agent_runs where case_id in (${cases})`;
  sql(`
    delete from jobs where payload->>'case_id' in (select id::text from collection_cases where invoice_id in (${invoices}));
    -- audit_log is append-only for the app; only its FK to a seeded agent_run
    -- forces this test-owned exception, scoped to those runs' rows.
    alter table audit_log disable trigger audit_log_append_only;
    delete from audit_log where agent_run_id in (${runs});
    alter table audit_log enable trigger audit_log_append_only;
    delete from agent_actions where agent_run_id in (${runs});
    delete from agent_runs where case_id in (${cases});
    delete from promises_to_pay where case_id in (${cases});
    delete from approvals where case_id in (${cases});
    delete from collection_actions where case_id in (${cases});
    delete from disputes where case_id in (${cases});
    delete from risk_scores where case_id in (${cases}) or invoice_id in (${invoices});
    delete from documents where case_id in (${cases}) or customer_id in (${ids});
    delete from communications where case_id in (${cases});
    delete from collection_cases where id in (${cases});
    delete from payments where customer_id in (${ids}) or matched_invoice_id in (${invoices});
    delete from credit_notes where customer_id in (${ids});
    delete from purchase_orders where customer_id in (${ids});
    delete from contracts where customer_id in (${ids});
    delete from contacts where customer_id in (${ids});
    delete from invoices where customer_id in (${ids});
    delete from customers where id in (${ids});
  `);
}
