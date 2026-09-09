import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import { formatDaysOverdue } from "./format";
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
        <div>
          <h1>Invoices</h1>
          <p>Synced invoices for the current tenant.</p>
        </div>
      </header>

      <nav className={styles.filters} aria-label="Filter by aging bucket">
        <Link
          href={bucketHref(null)}
          className={activeBucket === null ? styles.filterActive : styles.filter}
          data-testid="bucket-filter-all"
          aria-current={activeBucket === null ? "true" : undefined}
        >
          All
        </Link>
        {BUCKETS.map((bucket) => (
          <Link
            key={bucket}
            href={bucketHref(bucket)}
            className={activeBucket === bucket ? styles.filterActive : styles.filter}
            data-testid={`bucket-filter-${bucket}`}
            aria-current={activeBucket === bucket ? "true" : undefined}
          >
            {bucket}
          </Link>
        ))}
      </nav>

      {loadError ? (
        <p data-testid="invoices-error">Unable to load invoices. Try again shortly.</p>
      ) : items.length === 0 ? (
        <div className={styles.empty} data-testid="invoices-empty">
          <p style={{ margin: "0 0 8px" }}>No invoices synced yet.</p>
          <Link href="/integrations">Connect a source in Integrations</Link>
        </div>
      ) : (
        <div className={styles.table} data-testid="invoices-table" role="table" aria-label="Invoices">
          <div className={styles.headerRow} role="row">
            <span className={styles.headerCell} role="columnheader">
              Customer
            </span>
            <span className={styles.headerCell} role="columnheader">
              Amount
            </span>
            <span className={styles.headerCell} role="columnheader">
              Balance
            </span>
            <span className={styles.headerCell} role="columnheader">
              Days overdue
            </span>
            <span className={styles.headerCell} role="columnheader">
              Blocker
            </span>
            <span className={styles.headerCell} role="columnheader">
              Case state
            </span>
          </div>
          {items.map((item) => (
            <Link
              key={item.id}
              href={`/invoices/${item.id}`}
              className={styles.row}
              role="row"
              data-testid={`invoice-row-${item.id}`}
            >
              <span className={styles.cell} role="cell">
                {item.customer_name}
              </span>
              <span className={styles.cell} role="cell" data-testid={`amount-${item.id}`}>
                {formatCents(item.amount_cents)}
              </span>
              <span className={styles.cell} role="cell" data-testid={`balance-${item.id}`}>
                {formatCents(item.balance_cents)}
              </span>
              <span className={styles.cell} role="cell">
                {formatDaysOverdue(item.days_overdue, item.balance_cents)}
              </span>
              <span className={styles.cell} role="cell">
                {item.blocker ?? "—"}
              </span>
              <span className={styles.cell} role="cell">
                {item.case_state ?? "—"}
              </span>
            </Link>
          ))}
        </div>
      )}
    </main>
  );
}
