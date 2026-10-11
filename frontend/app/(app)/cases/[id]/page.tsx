import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { notFound } from "next/navigation";
import { ApiError } from "@/lib/api";
import { serverApiFetch } from "@/lib/api-server";
import { formatCents } from "@/lib/money";
import { formatDate } from "../../invoices/format";
import styles from "../cases.module.css";
import { BLOCKER_MEANING, STATE_LABEL, evidenceHref, formatConfidence } from "../format";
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
        <p className="empty" data-testid="case-detail-error">Unable to load this case. Try again shortly.</p>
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
        <div className={styles.detailHead} data-case-state={c.state}>
          <span className="state">{STATE_LABEL[c.state]}</span>
          <h1>Case {c.invoice.number}</h1>
          <Link href={`/customers/${c.customer.id}`} className="dim">
            {c.customer.name}
          </Link>
        </div>
        <div className="header-actions">
          {canFlagDispute && disputable && <FlagDispute caseId={id} />}
          <Link className="btn" href="/cases">
            Back to cases
          </Link>
        </div>
      </header>

      <dl className="facts-grid" aria-label="Case fields">
        <div data-case-state={c.state}>
          <dt>State</dt>
          <dd data-testid="detail-state" style={{ color: "var(--hue)", fontSize: 13 }}>
            {c.state}
          </dd>
        </div>
        <div>
          <dt>Balance</dt>
          <dd data-testid="detail-balance">{formatCents(c.invoice.balance_cents)}</dd>
        </div>
        <div>
          <dt>Days overdue</dt>
          <dd>{c.days_overdue}</dd>
        </div>
        <div>
          <dt>Due date</dt>
          <dd>{formatDate(c.invoice.due_date)}</dd>
        </div>
        <div>
          <dt>Opened</dt>
          <dd>{formatDate(c.opened_at.slice(0, 10))}</dd>
        </div>
        <div>
          <dt>Broken promises</dt>
          <dd style={c.break_count > 0 ? { color: "var(--st-BROKEN)" } : undefined}>{c.break_count}</dd>
        </div>
      </dl>

      <nav className="tabs" aria-label="Case tabs">
        <Link href={`/cases/${id}`} className="tab" aria-current={agentTab ? undefined : "true"}>
          Case
        </Link>
        <Link href={`/cases/${id}?tab=agent`} className="tab" aria-current={agentTab ? "true" : undefined}>
          Agent activity
        </Link>
      </nav>

      {agentTab ? (
        <AgentActivity caseId={id} getToken={getToken} />
      ) : (
        <>
          <div className={styles.columns}>
            <section aria-label="Diagnosed blocker">
              <h2 className="section-title">Diagnosed blocker</h2>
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

            <section aria-label="Evidence">
              <h2 className="section-title">Evidence</h2>
              {c.evidence.length === 0 ? (
                <p className={styles.meaning}>No evidence recorded.</p>
              ) : (
                <ul className="evidence-list" data-testid="detail-evidence">
                  {c.evidence.map((ref, i) => {
                    const href = evidenceHref(ref, c.invoice.id);
                    const label = `${ref.entity} · ${ref.field}`;
                    return (
                      <li key={`${ref.entity}-${ref.id}-${ref.field}`} data-testid={`evidence-${i}`}>
                        {href ? <Link href={href}>{label}</Link> : <span className="evidence-ref">{label}</span>}
                        <span className="evidence-note">{ref.note}</span>
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          </div>

          {c.draft && (
            <section className={styles.draftBox} aria-label="Draft">
              <h2>{c.draft.sent_body ? "Sent email" : "Draft"}</h2>
              <pre className="prose" data-testid="detail-draft">
                {c.draft.sent_body ?? c.draft.draft_body}
              </pre>
              {c.state === "AWAITING_APPROVAL" && (
                <p className={styles.draftMeta}>
                  <Link className="btn btn-primary" href="/approvals">
                    Review in Approvals
                  </Link>
                </p>
              )}
              {c.draft.reject_reason && <p className={styles.draftMeta}>Rejected: {c.draft.reject_reason}</p>}
            </section>
          )}

          <section className={styles.draftBox} aria-label="Thread">
            <h2>Thread</h2>
            <Link href={`/communications?case_id=${id}`} data-testid="thread-link">
              View communications
            </Link>
          </section>
        </>
      )}
    </main>
  );
}
