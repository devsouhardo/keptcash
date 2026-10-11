import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import type { CSSProperties } from "react";
import { notFound } from "next/navigation";
import { ApiError } from "@/lib/api";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import { formatDate } from "../../invoices/format";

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
        <p className="empty" data-testid="customer-detail-error">Unable to load this customer. Try again shortly.</p>
      </main>
    );
  }

  const broken = customer.promises.broken;
  return (
    <main className="workspace">
      <header className="workspace-header">
        <h1>{customer.name}</h1>
        <Link className="btn" href="/invoices">
          Back to invoices
        </Link>
      </header>

      <dl className="facts-grid" aria-label="Customer fields">
        <div>
          <dt>Total outstanding</dt>
          <dd data-testid="customer-outstanding">{formatCents(customer.total_outstanding_cents)}</dd>
        </div>
        <div>
          <dt>Overdue</dt>
          <dd data-testid="customer-overdue" style={customer.overdue_cents > 0 ? { color: "var(--age-2)" } : undefined}>
            {formatCents(customer.overdue_cents)}
          </dd>
        </div>
        <div>
          <dt>Promises kept</dt>
          <dd data-testid="customer-promises-kept" style={{ color: "var(--money)" }}>
            {customer.promises.kept}
          </dd>
        </div>
        <div>
          <dt>Promises broken</dt>
          <dd data-testid="customer-promises-broken" style={broken > 0 ? { color: "var(--st-BROKEN)" } : undefined}>
            {broken}
          </dd>
        </div>
      </dl>

      <section aria-label="Open invoices">
        <h2 className="section-title">Open invoices</h2>
        {customer.open_invoices.length === 0 ? (
          <p className="dim" data-testid="customer-open-invoices-empty">
            No open invoices.
          </p>
        ) : (
          <div
            className="table"
            style={{ "--cols": "minmax(140px, 1.4fr) repeat(3, minmax(110px, 1fr)) minmax(90px, 0.8fr)" } as CSSProperties}
            data-testid="customer-open-invoices"
            role="table"
            aria-label="Open invoices"
          >
            <div className="thead" role="row">
              <span role="columnheader">Invoice</span>
              <span role="columnheader" className="r">
                Amount
              </span>
              <span role="columnheader" className="r">
                Balance
              </span>
              <span role="columnheader">Due date</span>
              <span role="columnheader">Status</span>
            </div>
            {customer.open_invoices.map((invoice) => (
              <Link
                key={invoice.id}
                href={`/invoices/${invoice.id}`}
                className="trow"
                role="row"
                data-row
                data-testid={`customer-invoice-${invoice.id}`}
              >
                <span role="cell" className="mono">
                  {invoice.number}
                </span>
                <span role="cell" className="mono r dim">
                  {formatCents(invoice.amount_cents)}
                </span>
                <span role="cell" className="mono r">
                  {formatCents(invoice.balance_cents)}
                </span>
                <span role="cell" className="mono dim">
                  {formatDate(invoice.due_date)}
                </span>
                <span role="cell" className="dim">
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
