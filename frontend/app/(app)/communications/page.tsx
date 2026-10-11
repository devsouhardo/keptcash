import { auth } from "@clerk/nextjs/server";
import Link from "next/link";
import { ApiError } from "@/lib/api";
import { serverApiFetch } from "@/lib/api-server";
import { formatAt } from "../audit/format";
import { formatConfidence } from "../cases/format";
import type { CaseDetail } from "../cases/types";
import { CONFIDENCE_FLOOR, isLowConfidence } from "./format";
import styles from "./communications.module.css";
import type { ThreadResponse } from "./types";

export default async function CommunicationsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { case_id: caseIdParam } = await searchParams;
  const caseId = typeof caseIdParam === "string" ? caseIdParam : null;
  const { getToken } = await auth();

  if (!caseId) {
    return (
      <main className="workspace">
        <header className="workspace-header">
          <h1>Communications</h1>
        </header>
        <div className="empty">
          <p>Open a case&apos;s thread from its Case detail page.</p>
          <Link href="/cases">See cases</Link>
        </div>
      </main>
    );
  }

  let thread: ThreadResponse;
  let caseDetail: CaseDetail | null = null;
  try {
    [thread, caseDetail] = await Promise.all([
      serverApiFetch<ThreadResponse>(`/communications?case_id=${caseId}`, getToken),
      serverApiFetch<CaseDetail>(`/cases/${caseId}`, getToken).catch(() => null),
    ]);
  } catch (err) {
    const notFound = err instanceof ApiError && err.status === 404;
    return (
      <main className="workspace">
        <p className="empty" data-testid="communications-error">
          {notFound ? "Case not found." : "Unable to load this thread. Try again shortly."}
        </p>
      </main>
    );
  }

  return (
    <main className="workspace">
      <header className="workspace-header">
        <div className={styles.head}>
          <h1>Communications{caseDetail ? ` · ${caseDetail.invoice.number}` : ""}</h1>
          <span className="dim">{caseDetail?.customer.name ?? "Case thread"}</span>
        </div>
        <Link className="btn" href={`/cases/${caseId}`}>
          Back to case
        </Link>
      </header>

      <div className={styles.layout}>
        {thread.items.length === 0 ? (
          <div className="empty" data-testid="thread-empty">
            <p>No communications on this case yet.</p>
          </div>
        ) : (
          <ul className={styles.thread} data-testid="thread" aria-label="Communications thread">
            {thread.items.map((item) => (
              <li key={item.id} data-testid={`thread-item-${item.id}`} className={styles.item} data-direction={item.direction}>
                <div className={styles.meta}>
                  <span className={styles.direction} data-testid={`direction-${item.id}`}>
                    {item.direction === "outbound" ? "Outbound" : "Inbound"}
                  </span>
                  <span className="mono faint">{formatAt(item.occurred_at)}</span>
                  {item.edited && (
                    <span data-testid={`edited-${item.id}`} className={styles.badge}>
                      edited
                    </span>
                  )}
                  {item.bounced_at && (
                    <span data-testid={`bounced-${item.id}`} className={styles.badgeWarn}>
                      bounced
                    </span>
                  )}
                  {item.classification && (
                    <span
                      data-testid={`classification-${item.id}`}
                      className={isLowConfidence(item.classification_confidence) ? styles.badgeWarn : styles.badgeClass}
                    >
                      {item.classification} · confidence{" "}
                      <span data-testid={`confidence-${item.id}`}>{formatConfidence(item.classification_confidence)}</span>
                      {isLowConfidence(item.classification_confidence) && (
                        <span data-testid={`low-confidence-${item.id}`}> (low, floor {CONFIDENCE_FLOOR})</span>
                      )}
                    </span>
                  )}
                </div>
                <pre className="prose" data-testid={`body-${item.id}`}>
                  {item.sent_body ?? item.draft_body}
                </pre>
                {item.reject_reason && <p className={styles.rejected}>Rejected: {item.reject_reason}</p>}
              </li>
            ))}
          </ul>
        )}

        <aside className={styles.attachments} aria-label="Attachments">
          <h2>Attachments</h2>
          {thread.attachments.length === 0 ? (
            <p className="faint">None on this case.</p>
          ) : (
            <ul data-testid="attachments">
              {thread.attachments.map((doc) => (
                <li key={doc.id} data-testid={`attachment-${doc.id}`}>
                  <span className="mono">{doc.filename ?? doc.id}</span>
                  {doc.doc_type && <span className="faint"> · {doc.doc_type}</span>}
                </li>
              ))}
            </ul>
          )}
        </aside>
      </div>
    </main>
  );
}
