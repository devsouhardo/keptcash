import type { CaseState, EvidenceRef } from "./types";

/** Human labels for the state machine (planning pack §10). */
export const STATE_LABEL: Record<CaseState, string> = {
  NEW: "New",
  DIAGNOSING: "Diagnosing",
  AWAITING_APPROVAL: "Awaiting approval",
  CONTACTED: "Contacted",
  PROMISE_TO_PAY: "Promise to pay",
  BROKEN: "Broken promise",
  DISPUTED: "Disputed",
  HUMAN_REVIEW: "Human review",
  CLOSED: "Closed",
};

/** What the staffer does next for a case in this state, or what they wait for. */
export const NEXT_ACTION: Record<CaseState, { label: string; href?: string; passive?: boolean }> = {
  NEW: { label: "Opening", passive: true },
  DIAGNOSING: { label: "Engine working", passive: true },
  AWAITING_APPROVAL: { label: "Review draft", href: "/approvals" },
  CONTACTED: { label: "Awaiting reply", passive: true },
  PROMISE_TO_PAY: { label: "Watching promise", passive: true },
  BROKEN: { label: "Promise broken" },
  DISPUTED: { label: "Resolve dispute" },
  HUMAN_REVIEW: { label: "Take over" },
  CLOSED: { label: "Closed", passive: true },
};

/** Blocker taxonomy (planning pack §1): meaning + the action it implies. */
export const BLOCKER_MEANING: Record<string, string> = {
  missing_po: "Missing or wrong PO reference on the invoice. Next: request the corrected document.",
  billing_error: "Billing error or amount dispute claimed. Next: investigate; a human resolves it.",
  approval_stuck: "Approval pending at the customer. Next: nudge the right contact.",
  cashflow: "Customer cash-flow problem. Next: payment plan (human-approved) or escalate.",
  forgetfulness: "Simple forgetfulness. Next: a reminder actually works.",
  wrong_contact: "Wrong contact or bounced email. Next: find the right inbox.",
};

/** Confidence is shown as plain text, never a gauge (issue #22). */
export function formatConfidence(value: number | null): string {
  return value === null ? "—" : value.toFixed(2);
}

/**
 * Where an evidence ref links so a human can verify the claim in one click.
 * Invoice refs go to the invoice; customer refs go to the case's invoice, which
 * shows the customer block — there is no customer screen yet. Other entities
 * (contact, dispute, payment) have no screen of their own and render as text.
 */
export function evidenceHref(ref: EvidenceRef, caseInvoiceId: string): string | null {
  if (ref.entity === "invoice") return `/invoices/${ref.id}`;
  if (ref.entity === "customer") return `/invoices/${caseInvoiceId}`;
  return null;
}
