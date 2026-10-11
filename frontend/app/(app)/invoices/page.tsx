import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import type { CSSProperties } from "react";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import { CASE_STATES } from "../cases/types";
import { bucketHue, formatDaysOverdue } from "./format";
import styles from "./invoices.module.css";
import type { Bucket, InvoicesResponse } from "./types";

const BUCKETS: Bucket[] = ["0-30", "31-60", "61-90", "90+"];

function bucketHref(bucket: Bucket | null): string {
  return bucket ? `/invoices?bucket=${bucket}` : "/invoices";
}

function normalizeBucketParam(bucket: string): Bucket {
  // A literal `+` in a query string is decoded as a space, so the 90+ bucket
  // arrives from Next's searchParams as "90 " even though the URL is correct.
  return (bucket === "90 " ? "90+" : bucket) as Bucket;
}

export default async function InvoicesPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { bucket: bucketParam } = await searchParams;
  const activeBucket = typeof bucketParam === "string" ? normalizeBucketParam(bucketParam) : null;

  const { getToken } = await auth();

  let items: InvoicesResponse["items"] = [];
  let loadError = false;
  try {
    const query = activeBucket ? `?bucket=${encodeURIComponent(activeBucket)}` : "";
    const data = await serverApiFetch<InvoicesResponse>(`/invoices${query}`, getToken);
    items = data.items;
  } catch {
    loadError = true;
  }

  return (
    <main className="workspace">
      <header className="workspace-header">
        <h1>Invoices</h1>
        {items.length > 0 && (
          <span className="mono faint">
            {items.length} shown · {formatCents(items.reduce((sum, i) => sum + i.balance_cents, 0))} open
          </span>
        )}
      </header>

      <nav className="filters" aria-label="Filter by aging bucket">
        <Link
          href={bucketHref(null)}
          className="filter"
          data-testid="bucket-filter-all"
          aria-current={activeBucket === null ? "true" : undefined}
        >
          All
        </Link>
        {BUCKETS.map((bucket) => (
          <Link
            key={bucket}
            href={bucketHref(bucket)}
            className="filter"
            data-heat
            style={{ "--hue": bucketHue(bucket) } as CSSProperties}
            data-testid={`bucket-filter-${bucket}`}
            aria-current={activeBucket === bucket ? "true" : undefined}
          >
            {bucket} days
          </Link>
        ))}
      </nav>

      {loadError ? (
        <p className="empty" data-testid="invoices-error">
          Unable to load invoices. Try again shortly.
        </p>
      ) : items.length === 0 ? (
        <div className="empty" data-testid="invoices-empty">
          <p>No invoices synced yet.</p>
          <Link href="/integrations">Connect a source in Integrations</Link>
        </div>
      ) : (
        <div className={`table ${styles.table}`} data-testid="invoices-table" role="table" aria-label="Invoices">
          <div className="thead" role="row">
            <span role="columnheader">Customer</span>
            <span role="columnheader">Invoice</span>
            <span role="columnheader" className="r">
              Amount
            </span>
            <span role="columnheader" className="r">
              Balance
            </span>
            <span role="columnheader">Overdue</span>
            <span role="columnheader">Blocker</span>
            <span role="columnheader">Case state</span>
          </div>
          {items.map((item) => {
            const caseState = (CASE_STATES as readonly string[]).includes(item.case_state ?? "") ? item.case_state : null;
            return (
              <Link
                key={item.id}
                href={`/invoices/${item.id}`}
                className="trow"
                role="row"
                data-row
                style={{ "--hue": bucketHue(item.bucket) } as CSSProperties}
                data-testid={`invoice-row-${item.id}`}
              >
                <span role="cell">{item.customer_name}</span>
                <span role="cell" className="mono dim">
                  {item.number}
                </span>
                <span role="cell" className="mono r dim" data-testid={`amount-${item.id}`}>
                  {formatCents(item.amount_cents)}
                </span>
                <span role="cell" className="mono r" data-testid={`balance-${item.id}`}>
                  {formatCents(item.balance_cents)}
                </span>
                <span role="cell" style={{ color: item.bucket ? "var(--hue)" : "var(--fg-3)" }}>
                  {formatDaysOverdue(item.days_overdue, item.balance_cents)}
                </span>
                <span role="cell" className="mono">
                  {item.blocker ?? "—"}
                </span>
                <span role="cell" className="mono" data-case-state={caseState ?? undefined} style={{ color: "var(--hue)" }}>
                  {item.case_state ?? "—"}
                </span>
              </Link>
            );
          })}
        </div>
      )}
    </main>
  );
}
