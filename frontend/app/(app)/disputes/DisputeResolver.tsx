"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { formatCents } from "@/lib/money";
import { formatAt } from "../audit/format";
import { formatDate } from "../invoices/format";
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
    router.replace(nextHref);
    router.refresh();
  };

  const { context } = detail;

  return (
    <div className={styles.detail} data-testid="dispute-detail">
      <section className={styles.box} aria-label="Side by side" data-testid="side-by-side">
        <h2>Claimed vs. invoiced</h2>
        <table className={styles.facts}>
          <tbody>
            <tr><td>Customer claims</td><td>{context.side_by_side.claimed.text}</td></tr>
            <tr><td>Invoiced amount</td><td>{formatCents(context.side_by_side.invoiced.amount_cents)}</td></tr>
            <tr><td>Balance</td><td>{formatCents(context.side_by_side.invoiced.balance_cents)}</td></tr>
            <tr><td>Terms</td><td>{context.side_by_side.invoiced.terms ?? "—"}</td></tr>
            {context.purchase_order && (
              <tr><td>Purchase order</td><td>{context.purchase_order.po_number ?? "—"}</td></tr>
            )}
            {context.contract && (
              <tr><td>Contract</td><td>{context.contract.title} ({context.contract.payment_terms ?? "—"})</td></tr>
            )}
          </tbody>
        </table>

        <h2 style={{ marginTop: 16 }}>Prior thread</h2>
        {context.prior_communications.length === 0 ? (
          <p className={styles.hint}>No prior communications.</p>
        ) : (
          <p className={styles.hint}>
            {context.prior_communications.length} prior message
            {context.prior_communications.length === 1 ? "" : "s"} —{" "}
            <Link href={`/communications?case_id=${detail.case_id}`}>view thread</Link>
          </p>
        )}
      </section>

      <section className={styles.box} aria-label="Resolve" data-testid="resolve-panel">
        <h2>
          {detail.case.invoice.number} · {detail.case.customer.name}
          <span className={styles.hint}> · due {formatDate(detail.case.invoice.due_date)}</span>
        </h2>

        {alreadyResolved ? (
          <p data-testid="already-resolved">
            Resolved: {detail.resolution} ({formatCents(detail.outcome_amount_cents ?? 0)}) at{" "}
            {formatAt(detail.flagged_at)}
          </p>
        ) : !canResolve ? (
          <p className={styles.hint} data-testid="staff-read-only">
            Read-only — a manager resolves disputes.
          </p>
        ) : (
          <div className={styles.form}>
            <textarea
              className={styles.textarea}
              value={resolution}
              onChange={(e) => setResolution(e.target.value)}
              placeholder="Resolution notes (required)"
              disabled={pending}
              data-testid="resolution-text"
              aria-label="Resolution"
            />
            <input
              className={styles.amount}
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
              onClick={submit}
              disabled={pending || resolution.trim() === "" || !validOutcome}
              data-testid="resolve-button"
            >
              {pending ? "Resolving…" : escalate ? "Resolve + escalate" : "Resolve + resume"}
            </button>
            {error && (
              <div className={styles.error} role="alert" data-testid="resolve-error">
                {error}
              </div>
            )}
          </div>
        )}

        <p className={styles.hint} style={{ marginTop: 12 }}>
          <Link href={`/cases/${detail.case_id}`}>Open case</Link>
        </p>
      </section>
    </div>
  );
}
