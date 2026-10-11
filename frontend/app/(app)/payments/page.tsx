import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import { formatDate } from "../invoices/format";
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
        <h1>Payments</h1>
        {!loadError && (
          <span className="mono" style={{ color: unmatched.length > 0 ? "var(--money)" : "var(--fg-3)" }}>
            {unmatched.length === 1 ? "1 payment" : `${unmatched.length} payments`} waiting for a match
          </span>
        )}
      </header>

      {loadError ? (
        <p className="empty" data-testid="payments-error">
          Unable to load payments. Try again shortly.
        </p>
      ) : (
        <>
          <UnmatchedQueue items={unmatched} />

          <h2 className={styles.sectionTitle}>Matched</h2>
          {matched.length === 0 ? (
            <p className="dim" data-testid="matched-empty">
              No payments matched yet.
            </p>
          ) : (
            <div className={`table ${styles.history}`} data-testid="matched-table" role="table" aria-label="Matched payments">
              <div className="thead" role="row">
                {["Received", "Customer", "Amount", "Invoice", "Matched by"].map((label) => (
                  <span key={label} role="columnheader" className={label === "Amount" ? "r" : undefined}>
                    {label}
                  </span>
                ))}
              </div>
              {matched.map((p) => (
                <div key={p.id} className="trow" role="row" data-testid={`matched-row-${p.id}`}>
                  <span role="cell" className="mono dim">
                    {formatDate(p.received_date)}
                  </span>
                  <span role="cell">{p.customer_name ?? <span className="faint">Unknown customer</span>}</span>
                  <span role="cell" className="mono r money">
                    {formatCents(p.amount_cents)}
                  </span>
                  <span role="cell" className="mono">
                    <Link href={`/invoices/${p.invoice.id}`}>{p.invoice.number}</Link>
                  </span>
                  <span role="cell" className={p.matched_by === "human" ? styles.human : "faint"}>
                    {p.matched_by}
                  </span>
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </main>
  );
}
