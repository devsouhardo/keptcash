"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { formatCents } from "@/lib/money";
import { formatDate } from "../invoices/format";
import { COUNTS_EVENT } from "../shell/Nav";
import { toast } from "../shell/toast";
import { matchPayment } from "./actions";
import styles from "./payments.module.css";

type Candidate = { id: string; number: string; balance_cents: number; due_date: string };
export type UnmatchedPayment = {
  id: string;
  amount_cents: number;
  received_date: string;
  customer: { id: string; name: string } | null;
  candidates: Candidate[];
};

/**
 * The unmatched queue. Each payment lists its candidate invoices inline; one
 * click posts the match. A matched row leaves immediately and the server
 * re-render moves it into the history table. API errors show verbatim under
 * the row, which stays until the server says it is gone. An exact-amount
 * candidate is tinted green: it would settle the invoice in full.
 */
export function UnmatchedQueue({ items }: { items: UnmatchedPayment[] }) {
  const router = useRouter();
  const [matched, setMatched] = useState<ReadonlySet<string>>(new Set());
  const [leaving, setLeaving] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});

  const pick = async (payment: UnmatchedPayment, candidate: Candidate) => {
    setPending(payment.id);
    setErrors((prev) => ({ ...prev, [payment.id]: "" }));
    const result = await matchPayment(payment.id, candidate.id, crypto.randomUUID());
    setPending(null);
    if (!result.ok) {
      setErrors((prev) => ({ ...prev, [payment.id]: result.error }));
      return;
    }
    const closed = result.case?.state === "CLOSED";
    toast({
      title: `Matched ${formatCents(payment.amount_cents)} to ${candidate.number}`,
      detail: closed ? "Invoice settled, case closed and counted as recovered" : `Balance now ${formatCents(result.balance_cents)}`,
      tone: "money",
      link: { label: "Invoice", href: `/invoices/${candidate.id}` },
    });
    window.dispatchEvent(new Event(COUNTS_EVENT));
    // The row folds away first, then the server re-render moves it into the history table.
    setLeaving(payment.id);
    window.setTimeout(() => {
      setMatched((prev) => new Set(prev).add(payment.id));
      setLeaving(null);
      router.refresh();
    }, 240);
  };

  const visible = items.filter((p) => !matched.has(p.id));
  if (visible.length === 0) {
    return (
      <p className="empty" data-testid="payments-empty">
        Nothing unmatched. Payments the exact matcher cannot place land here.
      </p>
    );
  }

  return (
    <div className={`table ${styles.queue}`} data-testid="unmatched-table" role="table" aria-label="Unmatched payments">
      <div className="thead" role="row">
        {["Received", "Customer", "Amount", "Pick the invoice it settles"].map((label) => (
          <span key={label} role="columnheader" className={label === "Amount" ? "r" : undefined}>
            {label}
          </span>
        ))}
      </div>
      {visible.map((p) => (
        <div
          key={p.id}
          className={`trow ${styles.payment}${leaving === p.id ? " leaving" : ""}`}
          role="row"
          data-testid={`payment-row-${p.id}`}
        >
          <span role="cell" className="mono dim">
            {formatDate(p.received_date)}
          </span>
          <span role="cell">{p.customer?.name ?? <span className="faint">Unknown customer</span>}</span>
          <span role="cell" className={`mono r ${styles.amount}`}>
            {formatCents(p.amount_cents)}
          </span>
          <span role="cell" className={styles.candidateCell}>
            {p.candidates.length === 0 ? (
              <span className="faint">No open invoices</span>
            ) : (
              <span className={styles.candidates}>
                {p.candidates.map((c) => (
                  <button
                    key={c.id}
                    type="button"
                    className={`${styles.candidate}${c.balance_cents === p.amount_cents ? ` ${styles.exact}` : ""}`}
                    onClick={() => pick(p, c)}
                    disabled={pending !== null || leaving !== null}
                    data-testid={`candidate-${p.id}-${c.id}`}
                  >
                    <span className="mono">{c.number}</span>
                    <span className="mono faint">
                      {formatCents(c.balance_cents)} · due {formatDate(c.due_date)}
                    </span>
                  </button>
                ))}
              </span>
            )}
            {errors[p.id] && (
              <span className={`error-box ${styles.error}`} role="alert" data-testid={`match-error-${p.id}`}>
                {errors[p.id]}
              </span>
            )}
          </span>
        </div>
      ))}
    </div>
  );
}
