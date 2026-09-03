"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { formatCents } from "@/lib/money";
import { evidenceHref, formatConfidence } from "../cases/format";
import { formatDate } from "../invoices/format";
import type { CaseDetail } from "../cases/types";
import { decideDraft } from "./actions";
import styles from "./approvals.module.css";

/**
 * The human-send gate. The draft is editable; nothing is autosaved and nothing
 * leaves without Send. One Idempotency-Key per mounted editor, so a double
 * click or a retried request cannot send twice. API errors surface verbatim.
 */
export function ApprovalEditor({ detail, nextHref }: { detail: CaseDetail; nextHref: string }) {
  const router = useRouter();
  const draft = detail.draft;
  const [body, setBody] = useState(draft?.draft_body ?? "");
  const [reason, setReason] = useState("");
  const [pending, setPending] = useState<"send" | "reject" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [idempotencyKey] = useState(() => crypto.randomUUID());

  if (!draft) {
    return <p className={styles.hint}>This case has no draft to review.</p>;
  }

  const decide = async (action: "approve-send" | "reject-draft") => {
    setPending(action === "approve-send" ? "send" : "reject");
    setError(null);
    const payload =
      action === "approve-send"
        ? { edited_draft: body !== draft.draft_body ? body : undefined }
        : { reason: reason.trim() };
    const result = await decideDraft(detail.id, action, payload, idempotencyKey);
    if (!result.ok) {
      setError(result.error);
      setPending(null);
      return;
    }
    // Optimistic: leave this case behind and let the server re-render the queue.
    router.replace(nextHref);
    router.refresh();
  };

  const edited = body !== draft.draft_body;

  return (
    <div className={styles.editor} data-testid="approval-editor">
      <section className={styles.box} aria-label="Draft">
        <h2>
          Draft · {detail.invoice.number}
          {edited && <span className={styles.hint}> · edited</span>}
        </h2>
        <textarea
          className={styles.textarea}
          value={body}
          onChange={(e) => setBody(e.target.value)}
          disabled={pending !== null}
          data-testid="draft-editor"
          aria-label="Draft email"
        />
        <div className={styles.actions}>
          <button
            type="button"
            className={styles.send}
            onClick={() => decide("approve-send")}
            disabled={pending !== null || body.trim() === ""}
            data-testid="send-button"
          >
            {pending === "send" ? "Sending…" : "Send"}
          </button>
          <input
            className={styles.reason}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="Reject reason (required)"
            disabled={pending !== null}
            data-testid="reject-reason"
            aria-label="Reject reason"
          />
          <button
            type="button"
            className={styles.reject}
            onClick={() => decide("reject-draft")}
            disabled={pending !== null || reason.trim() === ""}
            data-testid="reject-button"
          >
            {pending === "reject" ? "Rejecting…" : "Reject"}
          </button>
        </div>
        <p className={styles.hint}>Edits are sent as written; the draft/sent diff is recorded.</p>
        {error && (
          <div className={styles.error} role="alert" data-testid="approval-error">
            {error}
          </div>
        )}
      </section>

      <div>
        <section className={styles.box} aria-label="Facts" data-testid="facts-panel">
          <h2>Facts (from the ledger)</h2>
          <table className={styles.facts}>
            <tbody>
              <tr><td>invoice_number</td><td>{detail.invoice.number}</td></tr>
              <tr><td>amount</td><td>{formatCents(detail.invoice.balance_cents)}</td></tr>
              <tr><td>due_date</td><td>{formatDate(detail.invoice.due_date)}</td></tr>
              <tr><td>days_overdue</td><td>{detail.days_overdue}</td></tr>
              <tr><td>customer_name</td><td>{detail.customer.name}</td></tr>
              <tr>
                <td>blocker</td>
                <td>
                  {detail.blocker_type ?? "—"}{" "}
                  <span className={styles.hint}>{formatConfidence(detail.blocker_confidence)}</span>
                </td>
              </tr>
            </tbody>
          </table>
        </section>
        <section className={styles.box} style={{ marginTop: 12 }} aria-label="Evidence">
          <h2>Evidence</h2>
          {detail.evidence.length === 0 ? (
            <p className={styles.hint}>No evidence recorded.</p>
          ) : (
            <ul className={styles.evidence}>
              {detail.evidence.map((ref, i) => {
                const href = evidenceHref(ref, detail.invoice.id);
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
        <p className={styles.hint} style={{ marginTop: 12 }}>
          <Link href={`/cases/${detail.id}`}>Open case</Link>
        </p>
      </div>
    </div>
  );
}
