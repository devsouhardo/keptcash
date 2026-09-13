import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { notFound } from "next/navigation";
import { ApiError } from "@/lib/api";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import { formatDate } from "../../invoices/format";
import styles from "../../invoices/invoices.module.css";

type CustomerDetail = {
  id: string;
  name: string;
  total_outstanding_cents: number;
  overdue_cents: number;
  promises: {
    kept: number;
    broken: number;
  };
  open_invoices: Array<{
    id: string;
    number: string;
    amount_cents: number;
    balance_cents: number;
    due_date: string;
    status: string;
  }>;
};

export default async function CustomerDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  const { getToken } = await auth();

  let customer: CustomerDetail;
  try {
    customer = await serverApiFetch<CustomerDetail>(`/customers/${id}`, getToken);
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      notFound();
    }
    return (
      <main className="workspace">
        <p data-testid="customer-detail-error">Unable to load this customer. Try again shortly.</p>
      </main>
    );
  }

  return (
    <main className="workspace">
      <header className="workspace-header">
        <div>
          <h1>{customer.name}</h1>
          <p>Customer detail</p>
        </div>
        <Link href="/invoices">Back to invoices</Link>
      </header>

      <dl className={styles.detailGrid} aria-label="Customer fields">
        <div className={styles.detailField}>
          <dt>Total outstanding</dt>
          <dd data-testid="customer-outstanding">{formatCents(customer.total_outstanding_cents)}</dd>
        </div>
        <div className={styles.detailField}>
          <dt>Overdue</dt>
          <dd data-testid="customer-overdue">{formatCents(customer.overdue_cents)}</dd>
        </div>
        <div className={styles.detailField}>
          <dt>Promises kept</dt>
          <dd data-testid="customer-promises-kept">{customer.promises.kept}</dd>
        </div>
        <div className={styles.detailField}>
          <dt>Promises broken</dt>
          <dd data-testid="customer-promises-broken">{customer.promises.broken}</dd>
        </div>
      </dl>

      <section aria-label="Open invoices" style={{ marginTop: 28 }}>
        <h2 style={{ margin: "0 0 12px", fontSize: 13, fontWeight: 400, color: "#a4a4a4" }}>
          Open invoices
        </h2>
        {customer.open_invoices.length === 0 ? (
          <p data-testid="customer-open-invoices-empty">No open invoices.</p>
        ) : (
          <div
            className={styles.table}
            style={{ gridTemplateColumns: "minmax(160px, 2fr) repeat(4, minmax(120px, 1fr))" }}
            data-testid="customer-open-invoices"
            role="table"
            aria-label="Open invoices"
          >
            <div className={styles.headerRow} role="row">
              <span className={styles.headerCell} role="columnheader">
                Invoice
              </span>
              <span className={styles.headerCell} role="columnheader">
                Amount
              </span>
              <span className={styles.headerCell} role="columnheader">
                Balance
              </span>
              <span className={styles.headerCell} role="columnheader">
                Due date
              </span>
              <span className={styles.headerCell} role="columnheader">
                Status
              </span>
            </div>
            {customer.open_invoices.map((invoice) => (
              <Link
                key={invoice.id}
                href={`/invoices/${invoice.id}`}
                className={styles.row}
                role="row"
                data-testid={`customer-invoice-${invoice.id}`}
              >
                <span className={styles.cell} role="cell">
                  {invoice.number}
                </span>
                <span className={styles.cell} role="cell">
                  {formatCents(invoice.amount_cents)}
                </span>
                <span className={styles.cell} role="cell">
                  {formatCents(invoice.balance_cents)}
                </span>
                <span className={styles.cell} role="cell">
                  {formatDate(invoice.due_date)}
                </span>
                <span className={styles.cell} role="cell">
                  {invoice.status}
                </span>
              </Link>
            ))}
          </div>
        )}
      </section>
    </main>
  );
}
