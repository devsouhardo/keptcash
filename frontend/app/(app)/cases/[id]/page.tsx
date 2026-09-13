import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { notFound } from "next/navigation";
import { ApiError } from "@/lib/api";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import { formatDate } from "../../invoices/format";
import invoiceStyles from "../../invoices/invoices.module.css";
import styles from "../cases.module.css";
import { BLOCKER_MEANING, evidenceHref, formatConfidence } from "../format";
import type { CaseDetail } from "../types";
import { AgentActivity } from "./AgentActivity";
import { FlagDispute } from "./FlagDispute";

// Mirrors backend/app/auth.py's ROLE_RANKS — the UI must not offer an action
// the API would reject, but the API is the actual enforcement point.
const ROLE_RANKS: Record<string, number> = { staff: 10, manager: 20, admin: 30 };

function roleRank(clerkRole: string | undefined): number {
  if (!clerkRole) return 0;
  return ROLE_RANKS[clerkRole.replace(/^org:/, "")] ?? 0;
}

export default async function CaseDetailPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { id } = await params;
  const { tab } = await searchParams;
  const agentTab = tab === "agent";
  const { getToken } = await auth();

  let c: CaseDetail;
  try {
    c = await serverApiFetch<CaseDetail>(`/cases/${id}`, getToken);
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      notFound();
    }
    return (
      <main className="workspace">
        <p data-testid="case-detail-error">Unable to load this case. Try again shortly.</p>
      </main>
    );
  }

  let canFlagDispute = false;
  try {
    const me = await serverApiFetch<{ clerk_role: string }>("/me", getToken);
    canFlagDispute = roleRank(me.clerk_role) >= ROLE_RANKS.staff;
  } catch {
    canFlagDispute = false;
  }
  const disputable = c.state !== "DISPUTED" && c.state !== "CLOSED";

  return (
    <main className="workspace">
      <header className="workspace-header">
        <div>
          <h1>Case {c.invoice.number}</h1>
          <p>{c.customer.name}</p>
        </div>
        {canFlagDispute && disputable && <FlagDispute caseId={id} />}
        <Link href="/cases">Back to cases</Link>
      </header>

      <dl className={invoiceStyles.detailGrid} aria-label="Case fields">
        <div className={invoiceStyles.detailField}>
          <dt>State</dt>
          <dd data-testid="detail-state">{c.state}</dd>
        </div>
        <div className={invoiceStyles.detailField}>
          <dt>Balance</dt>
          <dd data-testid="detail-balance">{formatCents(c.invoice.balance_cents)}</dd>
        </div>
        <div className={invoiceStyles.detailField}>
          <dt>Days overdue</dt>
          <dd>{c.days_overdue}</dd>
        </div>
        <div className={invoiceStyles.detailField}>
          <dt>Due date</dt>
          <dd>{formatDate(c.invoice.due_date)}</dd>
        </div>
        <div className={invoiceStyles.detailField}>
          <dt>Opened</dt>
          <dd>{formatDate(c.opened_at.slice(0, 10))}</dd>
        </div>
        <div className={invoiceStyles.detailField}>
          <dt>Broken promises</dt>
          <dd>{c.break_count}</dd>
        </div>
      </dl>

      <nav className={styles.tabs} aria-label="Case tabs">
        <Link
          href={`/cases/${id}`}
          className={agentTab ? styles.tab : styles.tabActive}
          aria-current={agentTab ? undefined : "true"}
        >
          Case
        </Link>
        <Link
          href={`/cases/${id}?tab=agent`}
          className={agentTab ? styles.tabActive : styles.tab}
          aria-current={agentTab ? "true" : undefined}
        >
          Agent activity
        </Link>
      </nav>

      {agentTab ? (
        <AgentActivity caseId={id} getToken={getToken} />
      ) : (
        <>
          <div className={styles.columns}>
            <section className={styles.box} aria-label="Diagnosed blocker">
              <h2>Diagnosed blocker</h2>
              {c.blocker_type ? (
                <>
                  <div className={styles.blocker}>
                    <span data-testid="detail-blocker">{c.blocker_type}</span>
                    <span className={styles.confidence}>
                      confidence <span data-testid="detail-confidence">{formatConfidence(c.blocker_confidence)}</span>
                    </span>
                  </div>
                  <p className={styles.meaning}>{BLOCKER_MEANING[c.blocker_type] ?? ""}</p>
                </>
              ) : (
                <p className={styles.meaning} data-testid="detail-blocker-pending">
                  Not diagnosed yet.
                </p>
              )}
            </section>

            <section className={styles.box} aria-label="Evidence">
              <h2>Evidence</h2>
              {c.evidence.length === 0 ? (
                <p className={styles.meaning}>No evidence recorded.</p>
              ) : (
                <ul className={styles.evidence} data-testid="detail-evidence">
                  {c.evidence.map((ref, i) => {
                    const href = evidenceHref(ref, c.invoice.id);
                    const label = `${ref.entity} · ${ref.field}`;
                    return (
                      <li key={`${ref.entity}-${ref.id}-${ref.field}`} data-testid={`evidence-${i}`}>
                        {href ? <Link href={href}>{label}</Link> : label}
                        <span className={styles.note}>{ref.note}</span>
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          </div>

          {c.draft && (
            <section className={styles.box} style={{ marginTop: 18 }} aria-label="Draft">
              <h2>{c.draft.sent_body ? "Sent email" : "Draft"}</h2>
              <pre className={styles.draft} data-testid="detail-draft">
                {c.draft.sent_body ?? c.draft.draft_body}
              </pre>
              {c.state === "AWAITING_APPROVAL" && (
                <p className={styles.meaning}>
                  <Link href="/approvals">Review in Approvals</Link>
                </p>
              )}
              {c.draft.reject_reason && (
                <p className={styles.meaning}>Rejected: {c.draft.reject_reason}</p>
              )}
            </section>
          )}

          <section className={styles.box} style={{ marginTop: 18 }} aria-label="Thread">
            <h2>Thread</h2>
            <p className={styles.meaning}>
              <Link href={`/communications?case_id=${id}`} data-testid="thread-link">
                View communications
              </Link>
            </p>
          </section>
        </>
      )}
    </main>
  );
}
