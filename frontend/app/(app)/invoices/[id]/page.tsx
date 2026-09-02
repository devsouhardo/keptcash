import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { notFound } from "next/navigation";
import { ApiError } from "@/lib/api";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import { formatDate, formatDateTime, formatDaysOverdue } from "../format";
import styles from "../invoices.module.css";
import type { InvoiceDetail } from "../types";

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
        <p data-testid="invoice-detail-error">Unable to load this invoice. Try again shortly.</p>
      </main>
    );
  }

  return (
    <main className="workspace">
      <header className="workspace-header">
        <div>
          <h1>Invoice {invoice.number}</h1>
          <p>{invoice.customer.name}</p>
        </div>
        <Link href="/invoices">Back to invoices</Link>
      </header>

      <dl className={styles.detailGrid} aria-label="Invoice fields">
        <div className={styles.detailField}>
          <dt>Amount</dt>
          <dd data-testid="detail-amount">{formatCents(invoice.amount_cents)}</dd>
        </div>
        <div className={styles.detailField}>
          <dt>Balance</dt>
          <dd data-testid="detail-balance">{formatCents(invoice.balance_cents)}</dd>
        </div>
        <div className={styles.detailField}>
          <dt>Days overdue</dt>
          <dd data-testid="detail-days-overdue">{formatDaysOverdue(invoice.days_overdue, invoice.balance_cents)}</dd>
        </div>
        <div className={styles.detailField}>
          <dt>Due date</dt>
          <dd>{formatDate(invoice.due_date)}</dd>
        </div>
        <div className={styles.detailField}>
          <dt>Status</dt>
          <dd>{invoice.status}</dd>
        </div>
        <div className={styles.detailField}>
          <dt>Blocker</dt>
          <dd>{invoice.blocker ?? "—"}</dd>
        </div>
        <div className={styles.detailField}>
          <dt>Case state</dt>
          <dd>{invoice.case_state ?? "—"}</dd>
        </div>
      </dl>

      <section aria-label="Timeline" style={{ marginTop: 28 }}>
        <h2 style={{ margin: "0 0 12px", fontSize: 13, fontWeight: 400, color: "#a4a4a4" }}>
          Timeline
        </h2>
        <ol className={styles.timeline} data-testid="invoice-timeline">
          {invoice.timeline.map((event, index) => (
            <li key={index} className={styles.timelineEvent} data-testid={`timeline-event-${index}`}>
              <span className={styles.timelineAt}>{formatDateTime(event.at)}</span>
              <span className={styles.timelineKind}>{event.kind}</span>
              <span>{event.summary}</span>
            </li>
          ))}
        </ol>
      </section>
    </main>
  );
}
