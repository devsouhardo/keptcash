import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import { formatAt } from "../audit/format";
import invoiceStyles from "../invoices/invoices.module.css";
import { DisputeResolver } from "./DisputeResolver";
import styles from "./disputes.module.css";
import type { DisputeDetail, DisputesResponse } from "./types";

// Mirrors backend/app/auth.py's ROLE_RANKS — the UI must not offer an action
// the API would reject, but the API is the actual enforcement point.
const ROLE_RANKS: Record<string, number> = { staff: 10, manager: 20, admin: 30 };

function roleRank(clerkRole: string | undefined): number {
  if (!clerkRole) return 0;
  return ROLE_RANKS[clerkRole.replace(/^org:/, "")] ?? 0;
}

export default async function DisputesPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { dispute: disputeParam } = await searchParams;
  const { getToken } = await auth();

  let queue: DisputesResponse["items"] = [];
  let loadError = false;
  try {
    queue = (await serverApiFetch<DisputesResponse>("/disputes", getToken)).items;
  } catch {
    loadError = true;
  }

  let canResolve = false;
  try {
    const me = await serverApiFetch<{ clerk_role: string }>("/me", getToken);
    canResolve = roleRank(me.clerk_role) >= ROLE_RANKS.manager;
  } catch {
    canResolve = false;
  }

  const selectedId =
    typeof disputeParam === "string" && queue.some((d) => d.id === disputeParam)
      ? disputeParam
      : queue[0]?.id;
  let detail: DisputeDetail | null = null;
  if (selectedId) {
    try {
      detail = await serverApiFetch<DisputeDetail>(`/disputes/${selectedId}`, getToken);
    } catch {
      loadError = true;
    }
  }
  const next = queue.find((d) => d.id !== selectedId);
  const nextHref = next ? `/disputes?dispute=${next.id}` : "/disputes";

  return (
    <main className="workspace">
      <header className="workspace-header">
        <div>
          <h1>Disputes</h1>
          <p>{queue.length === 1 ? "1 open dispute" : `${queue.length} open disputes`}. Prepared context, side by side.</p>
        </div>
      </header>

      {loadError ? (
        <p data-testid="disputes-error">Unable to load the disputes queue. Try again shortly.</p>
      ) : queue.length === 0 ? (
        <div className={invoiceStyles.empty} data-testid="disputes-empty">
          <p>No open disputes right now.</p>
        </div>
      ) : (
        <>
          <div className={styles.table} data-testid="disputes-table" role="table" aria-label="Open disputes">
            <div className={invoiceStyles.headerRow} role="row">
              {["Customer", "Invoice", "Balance", "Claimed reason", "Flagged"].map((label) => (
                <span key={label} className={invoiceStyles.headerCell} role="columnheader">
                  {label}
                </span>
              ))}
            </div>
            {queue.map((item) => (
              <Link
                key={item.id}
                href={`/disputes?dispute=${item.id}`}
                className={`${invoiceStyles.row} ${item.id === selectedId ? styles.rowSelected : ""}`}
                role="row"
                aria-current={item.id === selectedId ? "true" : undefined}
                data-testid={`dispute-row-${item.id}`}
              >
                <span className={`${invoiceStyles.cell} ${styles.cell}`} role="cell">{item.customer.name}</span>
                <span className={`${invoiceStyles.cell} ${styles.cell}`} role="cell">{item.invoice.number}</span>
                <span className={`${invoiceStyles.cell} ${styles.cell}`} role="cell">{formatCents(item.invoice.balance_cents)}</span>
                <span className={`${invoiceStyles.cell} ${styles.cell} ${styles.truncate}`} role="cell">{item.reason_claimed}</span>
                <span className={`${invoiceStyles.cell} ${styles.cell}`} role="cell">{formatAt(item.flagged_at)}</span>
              </Link>
            ))}
          </div>
          {detail && (
            <DisputeResolver key={detail.id} detail={detail} canResolve={canResolve} nextHref={nextHref} />
          )}
        </>
      )}
    </main>
  );
}
