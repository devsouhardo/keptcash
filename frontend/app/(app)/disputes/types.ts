export type DisputeItem = {
  id: string;
  case_id: string;
  reason_claimed: string;
  flagged_at: string;
  resolution: string | null;
  outcome_amount_cents: number | null;
  state: string;
  invoice: { id: string; number: string; balance_cents: number; due_date: string };
  customer: { name: string };
};

export type DisputesResponse = { items: DisputeItem[] };

export type PriorCommunication = { id: string; direction: string; body: string; occurred_at: string | null };

export type DisputeContext = {
  invoice: {
    id: string;
    number: string;
    amount_cents: number;
    balance_cents: number;
    issued_date: string | null;
    due_date: string | null;
    po_reference: string | null;
    status: string;
    customer_terms: string | null;
  };
  purchase_order: { id: string; po_number: string | null; amount_cents: number | null } | null;
  contract: { id: string; title: string | null; payment_terms: string | null } | null;
  side_by_side: {
    claimed: { text: string };
    invoiced: { terms: string | null; amount_cents: number; balance_cents: number };
  };
  prior_communications: PriorCommunication[];
  retrieved_documents: { document_id: string; content: string }[];
};

export type DisputeDetail = {
  id: string;
  case_id: string;
  reason_claimed: string;
  flagged_at: string;
  resolution: string | null;
  outcome_amount_cents: number | null;
  resolved_by: string | null;
  case: {
    id: string;
    state: string;
    invoice: { id: string; number: string; balance_cents: number; due_date: string };
    customer: { name: string };
  };
  context: DisputeContext;
};
