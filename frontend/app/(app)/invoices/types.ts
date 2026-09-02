export type Bucket = "0-30" | "31-60" | "61-90" | "90+";

// Null until #16 (blocker diagnosis) / #19 (case engine) land — the API
// always sends the key, the UI always renders an em-dash placeholder for it.
export type InvoiceListItem = {
  id: string;
  number: string;
  customer_name: string;
  amount_cents: number;
  balance_cents: number;
  due_date: string;
  days_overdue: number;
  bucket: Bucket | null;
  status: string;
  blocker: string | null;
  case_state: string | null;
};

export type InvoicesResponse = {
  items: InvoiceListItem[];
  next_cursor: string | null;
};

export type TimelineEvent = {
  at: string;
  kind: string;
  summary: string;
  ref: string | null;
};

export type InvoiceDetail = {
  id: string;
  number: string;
  amount_cents: number;
  balance_cents: number;
  issued_date: string;
  due_date: string;
  po_reference: string | null;
  status: string;
  days_overdue: number;
  bucket: Bucket | null;
  blocker: string | null;
  case_state: string | null;
  customer: { id: string; name: string; terms: string | null };
  timeline: TimelineEvent[];
};
