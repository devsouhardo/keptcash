import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import { formatDate } from "../invoices/format";
import invoiceStyles from "../invoices/invoices.module.css";
import styles from "./payments.module.css";
import { UnmatchedQueue, type UnmatchedPayment } from "./UnmatchedQueue";

type MatchedPayment = {
  id: string;
  amount_cents: number;
  received_date: string;
  matched_by: "exact" | "human";
  invoice: { id: string; number: string };
  customer_name: string | null;
};

export default async function PaymentsPage() {
  const { getToken } = await auth();

  let unmatched: UnmatchedPayment[] = [];
  let matched: MatchedPayment[] = [];
  let loadError = false;
  try {
    [unmatched, matched] = await Promise.all([
      serverApiFetch<{ items: UnmatchedPayment[] }>("/payments/unmatched", getToken).then((r) => r.items),
      serverApiFetch<{ items: MatchedPayment[] }>("/payments/matched", getToken).then((r) => r.items),
    ]);
  } catch {
    loadError = true;
  }

  return (
    <main className="workspace">
      <header className="workspace-header">
        <div>
          <h1>Payments</h1>
          <p>
            {unmatched.length === 1 ? "1 payment" : `${unmatched.length} payments`} waiting for a match. Pick the
            invoice each one settles.
          </p>
        </div>
      </header>

      {loadError ? (
        <p data-testid="payments-error">Unable to load payments. Try again shortly.</p>
      ) : (
        <>
          <UnmatchedQueue items={unmatched} />

          <h2 className={styles.sectionTitle}>Matched</h2>
          {matched.length === 0 ? (
            <p className={styles.hint} data-testid="matched-empty">No payments matched yet.</p>
          ) : (
            <div className={styles.history} data-testid="matched-table" role="table" aria-label="Matched payments">
              <div className={invoiceStyles.headerRow} role="row">
                {["Received", "Customer", "Amount", "Invoice", "Matched by"].map((label) => (
                  <span key={label} className={invoiceStyles.headerCell} role="columnheader">
                    {label}
                  </span>
                ))}
              </div>
              {matched.map((p) => (
                <div key={p.id} className={invoiceStyles.row} role="row" data-testid={`matched-row-${p.id}`}>
                  <span className={invoiceStyles.cell} role="cell">{formatDate(p.received_date)}</span>
                  <span className={invoiceStyles.cell} role="cell">{p.customer_name ?? <span className={styles.hint}>Unknown customer</span>}</span>
                  <span className={invoiceStyles.cell} role="cell">{formatCents(p.amount_cents)}</span>
                  <span className={invoiceStyles.cell} role="cell">
                    <Link href={`/invoices/${p.invoice.id}`}>{p.invoice.number}</Link>
                  </span>
                  <span className={`${invoiceStyles.cell} ${styles.hint}`} role="cell">{p.matched_by}</span>
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </main>
  );
}
