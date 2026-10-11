"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { formatCents } from "@/lib/money";
import { formatAt } from "../audit/format";
import { formatDate } from "../invoices/format";
import { COUNTS_EVENT } from "../shell/Nav";
import { toast } from "../shell/toast";
import { resolveDispute } from "./actions";
import styles from "./disputes.module.css";
import type { DisputeDetail } from "./types";

/**
 * Manager sees the resolve form; staff sees the same prepared context
 * read-only (the API's own role gate on resolve-dispute is the real
 * enforcement — this just doesn't offer a control the API would 403).
 */
export function DisputeResolver({
  detail,
  canResolve,
  nextHref,
}: {
  detail: DisputeDetail;
  canResolve: boolean;
  nextHref: string;
}) {
  const router = useRouter();
  const [resolution, setResolution] = useState("");
  const [outcome, setOutcome] = useState("");
  const [escalate, setEscalate] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const alreadyResolved = detail.resolution !== null;
  const outcomeCents = Math.round(Number(outcome) * 100);
  const validOutcome = outcome.trim() !== "" && !Number.isNaN(outcomeCents) && outcomeCents >= 0;

  const submit = async () => {
    if (!resolution.trim() || !validOutcome) return;
    setPending(true);
    setError(null);
    const result = await resolveDispute(detail.case_id, {
      resolution: resolution.trim(),
      outcome_amount_cents: outcomeCents,
      escalate,
    });
    if (!result.ok) {
      setError(result.error);
      setPending(false);
      return;
    }
    toast({
      title: escalate ? "Dispute escalated" : "Dispute resolved",
      detail: `${detail.case.invoice.number} · ${escalate ? "sent to human review" : "collection resumes"}`,
    });
    window.dispatchEvent(new Event(COUNTS_EVENT));
    router.replace(nextHref);
    router.refresh();
  };

  const { context } = detail;

  return (
    <div className={styles.detail} data-testid="dispute-detail">
      <section aria-label="Side by side" data-testid="side-by-side">
        <div className={styles.sbs}>
          <div className={styles.claimed}>
            <h2>Customer claims</h2>
            <p>{context.side_by_side.claimed.text}</p>
          </div>
          <div>
            <h2>Invoiced</h2>
            <dl className={styles.facts}>
              <dt>Amount</dt>
              <dd className="mono">{formatCents(context.side_by_side.invoiced.amount_cents)}</dd>
              <dt>Balance</dt>
              <dd className="mono">{formatCents(context.side_by_side.invoiced.balance_cents)}</dd>
              <dt>Terms</dt>
              <dd>{context.side_by_side.invoiced.terms ?? "—"}</dd>
              {context.purchase_order && (
                <>
                  <dt>Purchase order</dt>
                  <dd className="mono">{context.purchase_order.po_number ?? "—"}</dd>
                </>
              )}
              {context.contract && (
                <>
                  <dt>Contract</dt>
                  <dd>
                    {context.contract.title} ({context.contract.payment_terms ?? "—"})
                  </dd>
                </>
              )}
            </dl>
          </div>
        </div>
        <p className={styles.hint}>
          {context.prior_communications.length === 0 ? (
            "No prior communications."
          ) : (
            <>
              {context.prior_communications.length} prior message
              {context.prior_communications.length === 1 ? "" : "s"} ·{" "}
              <Link href={`/communications?case_id=${detail.case_id}`}>view thread</Link>
            </>
          )}
        </p>
      </section>

      <section className={styles.resolve} aria-label="Resolve" data-testid="resolve-panel">
        <h2>
          {detail.case.invoice.number} · {detail.case.customer.name}
          <span className="faint mono"> · due {formatDate(detail.case.invoice.due_date)}</span>
        </h2>

        {alreadyResolved ? (
          <p data-testid="already-resolved">
            Resolved: {detail.resolution} ({formatCents(detail.outcome_amount_cents ?? 0)}) at{" "}
            {formatAt(detail.flagged_at)}
          </p>
        ) : !canResolve ? (
          <p className={styles.hint} data-testid="staff-read-only">
            Read-only. A manager resolves disputes.
          </p>
        ) : (
          <div className={styles.form}>
            <textarea
              className="field"
              value={resolution}
              onChange={(e) => setResolution(e.target.value)}
              placeholder="Resolution notes (required)"
              disabled={pending}
              data-testid="resolution-text"
              aria-label="Resolution"
            />
            <input
              className="field mono"
              value={outcome}
              onChange={(e) => setOutcome(e.target.value)}
              placeholder="Outcome amount (USD)"
              disabled={pending}
              inputMode="decimal"
              data-testid="outcome-amount"
              aria-label="Outcome amount"
            />
            <label className={styles.checkbox}>
              <input
                type="checkbox"
                checked={escalate}
                onChange={(e) => setEscalate(e.target.checked)}
                disabled={pending}
                data-testid="escalate-checkbox"
              />
              Escalate to human review instead of resuming
            </label>
            <button
              type="button"
              className={`btn ${escalate ? "" : "btn-primary"}`}
              onClick={submit}
              disabled={pending || resolution.trim() === "" || !validOutcome}
              data-testid="resolve-button"
            >
              {pending ? "Resolving…" : escalate ? "Resolve + escalate" : "Resolve + resume"}
            </button>
            {error && (
              <div className="error-box" role="alert" data-testid="resolve-error">
                {error}
              </div>
            )}
          </div>
        )}

        <p className={styles.hint} style={{ marginTop: 14 }}>
          <Link href={`/cases/${detail.case_id}`}>Open case</Link>
        </p>
      </section>
    </div>
  );
}
