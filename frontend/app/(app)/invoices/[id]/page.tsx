import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import type { CSSProperties } from "react";
import { notFound } from "next/navigation";
import { ApiError } from "@/lib/api";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import { bucketHue, formatDate, formatDateTime, formatDaysOverdue } from "../format";
import styles from "../invoices.module.css";
import type { InvoiceDetail } from "../types";

// The kinds backend/app/routes/invoices.py emits; anything new renders gray.
const KIND_HUE: Record<string, string> = { created: "var(--fg-2)", synced: "var(--accent)" };

export default async function InvoiceDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  const { getToken } = await auth();

  let invoice: InvoiceDetail;
  try {
    invoice = await serverApiFetch<InvoiceDetail>(`/invoices/${id}`, getToken);
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      notFound();
    }
    return (
      <main className="workspace">
        <p className="empty" data-testid="invoice-detail-error">Unable to load this invoice. Try again shortly.</p>
      </main>
    );
  }

  return (
    <main className="workspace">
      <header className="workspace-header">
        <div className={styles.header}>
          <h1>Invoice {invoice.number}</h1>
          <Link href={`/customers/${invoice.customer.id}`} className="dim">
            {invoice.customer.name}
          </Link>
        </div>
        <Link className="btn" href="/invoices">
          Back to invoices
        </Link>
      </header>

      <dl className="facts-grid" aria-label="Invoice fields">
        <div>
          <dt>Amount</dt>
          <dd data-testid="detail-amount">{formatCents(invoice.amount_cents)}</dd>
        </div>
        <div>
          <dt>Balance</dt>
          <dd data-testid="detail-balance">{formatCents(invoice.balance_cents)}</dd>
        </div>
        <div>
          <dt>Days overdue</dt>
          <dd
            data-testid="detail-days-overdue"
            style={{ color: bucketHue(invoice.bucket), fontSize: 14 }}
          >
            {formatDaysOverdue(invoice.days_overdue, invoice.balance_cents)}
          </dd>
        </div>
        <div>
          <dt>Due date</dt>
          <dd>{formatDate(invoice.due_date)}</dd>
        </div>
        <div>
          <dt>Status</dt>
          <dd>{invoice.status}</dd>
        </div>
        <div>
          <dt>Blocker</dt>
          <dd style={{ fontSize: 14 }}>{invoice.blocker ?? "—"}</dd>
        </div>
        <div data-case-state={invoice.case_state ?? undefined}>
          <dt>Case state</dt>
          <dd style={{ color: "var(--hue)", fontSize: 13 }}>{invoice.case_state ?? "—"}</dd>
        </div>
      </dl>

      <section aria-label="Timeline">
        <h2 className="section-title">Timeline</h2>
        <ol className={styles.timeline} data-testid="invoice-timeline">
          {invoice.timeline.map((event, index) => (
            <li
              key={index}
              className={styles.event}
              style={{ "--hue": KIND_HUE[event.kind] } as CSSProperties}
              data-testid={`timeline-event-${index}`}
            >
              <span className={styles.at}>{formatDateTime(event.at)}</span>
              <span className={styles.kind}>{event.kind}</span>
              <span>{event.summary}</span>
            </li>
          ))}
        </ol>
      </section>
    </main>
  );
}
