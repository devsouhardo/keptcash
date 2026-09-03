import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import { formatConfidence } from "../cases/format";
import type { CaseDetail, CasesResponse } from "../cases/types";
import invoiceStyles from "../invoices/invoices.module.css";
import { ApprovalEditor } from "./ApprovalEditor";
import styles from "./approvals.module.css";

export default async function ApprovalsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { case: caseParam } = await searchParams;
  const { getToken } = await auth();

  let queue: CasesResponse["items"] = [];
  let loadError = false;
  try {
    queue = (await serverApiFetch<CasesResponse>("/cases?state=AWAITING_APPROVAL", getToken)).items;
  } catch {
    loadError = true;
  }

  const selectedId =
    typeof caseParam === "string" && queue.some((c) => c.id === caseParam) ? caseParam : queue[0]?.id;
  let detail: CaseDetail | null = null;
  if (selectedId) {
    try {
      detail = await serverApiFetch<CaseDetail>(`/cases/${selectedId}`, getToken);
    } catch {
      loadError = true;
    }
  }
  // After a decision the editor moves to the next case in the queue (or the empty state).
  const next = queue.find((c) => c.id !== selectedId);
  const nextHref = next ? `/approvals?case=${next.id}` : "/approvals";

  return (
    <main className="workspace">
      <header className="workspace-header">
        <div>
          <h1>Approvals</h1>
          <p>{queue.length === 1 ? "1 draft waiting" : `${queue.length} drafts waiting`}. Check the facts, then the prose, then send.</p>
        </div>
      </header>

      {loadError ? (
        <p data-testid="approvals-error">Unable to load the approval queue. Try again shortly.</p>
      ) : queue.length === 0 ? (
        <div className={invoiceStyles.empty} data-testid="approvals-empty">
          <p style={{ margin: "0 0 8px" }}>Nothing to approve. Drafts land here once the engine grounds them.</p>
          <Link href="/cases">See cases</Link>
        </div>
      ) : (
        <>
          <div className={styles.table} data-testid="approvals-table" role="table" aria-label="Drafts awaiting approval">
            <div className={invoiceStyles.headerRow} role="row">
              {["Customer", "Invoice", "Balance", "Days overdue", "Blocker"].map((label) => (
                <span key={label} className={invoiceStyles.headerCell} role="columnheader">
                  {label}
                </span>
              ))}
            </div>
            {queue.map((item) => (
              <Link
                key={item.id}
                href={`/approvals?case=${item.id}`}
                className={`${invoiceStyles.row} ${item.id === selectedId ? styles.rowSelected : ""}`}
                role="row"
                aria-current={item.id === selectedId ? "true" : undefined}
                data-testid={`approval-row-${item.id}`}
              >
                <span className={`${invoiceStyles.cell} ${styles.cell}`} role="cell">{item.customer.name}</span>
                <span className={`${invoiceStyles.cell} ${styles.cell}`} role="cell">{item.invoice.number}</span>
                <span className={`${invoiceStyles.cell} ${styles.cell}`} role="cell">{formatCents(item.invoice.balance_cents)}</span>
                <span className={`${invoiceStyles.cell} ${styles.cell}`} role="cell">{item.days_overdue}</span>
                <span className={`${invoiceStyles.cell} ${styles.cell}`} role="cell">
                  {item.blocker_type ?? "—"} <span style={{ color: "#a4a4a4" }}>{formatConfidence(item.blocker_confidence)}</span>
                </span>
              </Link>
            ))}
          </div>
          {detail && <ApprovalEditor key={detail.id} detail={detail} nextHref={nextHref} />}
        </>
      )}
    </main>
  );
}
