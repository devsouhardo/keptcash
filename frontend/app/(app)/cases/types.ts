export const CASE_STATES = [
  "NEW",
  "DIAGNOSING",
  "AWAITING_APPROVAL",
  "CONTACTED",
  "PROMISE_TO_PAY",
  "BROKEN",
  "DISPUTED",
  "HUMAN_REVIEW",
  "CLOSED",
] as const;
export type CaseState = (typeof CASE_STATES)[number];

export type EvidenceRef = { entity: string; id: string; field: string; note: string };

export type CaseItem = {
  id: string;
  state: CaseState;
  blocker_type: string | null;
  blocker_confidence: number | null;
  evidence: EvidenceRef[];
  break_count: number;
  days_overdue: number;
  opened_at: string;
  closed_at: string | null;
  invoice: {
    id: string;
    number: string;
    amount_cents: number;
    balance_cents: number;
    issued_date: string;
    due_date: string;
    po_reference: string | null;
    status: string;
  };
  customer: { id: string; name: string };
};

export type CasesResponse = { items: CaseItem[]; counts: Partial<Record<CaseState, number>> };

export type CaseDraft = {
  communication_id: string;
  draft_body: string;
  sent_body: string | null;
  reject_reason: string | null;
};

export type CaseDetail = CaseItem & { draft: CaseDraft | null };
