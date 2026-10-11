import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import { formatAt } from "../audit/format";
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
        <h1>Disputes</h1>
        {queue.length > 0 && (
          <span className="mono" style={{ color: "var(--st-DISPUTED)" }}>
            {queue.length === 1 ? "1 open dispute" : `${queue.length} open disputes`}
          </span>
        )}
      </header>

      {loadError ? (
        <p className="empty" data-testid="disputes-error">
          Unable to load the disputes queue. Try again shortly.
        </p>
      ) : queue.length === 0 ? (
        <div className="empty" data-testid="disputes-empty">
          <p>No open disputes right now.</p>
        </div>
      ) : (
        <div className={styles.layout}>
          <div className={styles.queue} data-testid="disputes-table" role="table" aria-label="Open disputes">
            {queue.map((item) => (
              <Link
                key={item.id}
                href={`/disputes?dispute=${item.id}`}
                scroll={false}
                className={styles.qrow}
                role="row"
                data-row
                aria-current={item.id === selectedId ? "true" : undefined}
                data-testid={`dispute-row-${item.id}`}
              >
                <span role="cell" className={styles.qcust}>
                  {item.customer.name}
                </span>
                <span role="cell" className="mono">
                  {formatCents(item.invoice.balance_cents)}
                </span>
                <span role="cell" className={styles.qreason}>
                  {item.reason_claimed}
                </span>
                <span role="cell" className={`mono ${styles.qmeta}`}>
                  {item.invoice.number} · {formatAt(item.flagged_at).slice(0, 10)}
                </span>
              </Link>
            ))}
          </div>
          {detail && <DisputeResolver key={detail.id} detail={detail} canResolve={canResolve} nextHref={nextHref} />}
        </div>
      )}
    </main>
  );
}
