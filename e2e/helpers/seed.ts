import { deleteSeededCustomers, sql } from "./db";

/**
 * Seeds rows straight into Postgres, in the signed-in user's tenant, so a spec
 * exercises a flow instead of skipping on an empty environment. Every row is
 * tagged with one `e2e-<stamp>` so reruns never collide, and `cleanup()`
 * removes it all (children first) from `afterAll`.
 *
 * Only the rows that no user-facing flow can create without a live external
 * service (a synced invoice, a delivered reply, an LLM draft) are seeded; the
 * spec then drives the real UI / API / worker from there.
 */

type CaseState =
  | "NEW"
  | "DIAGNOSING"
  | "AWAITING_APPROVAL"
  | "CONTACTED"
  | "PROMISE_TO_PAY"
  | "BROKEN"
  | "DISPUTED"
  | "HUMAN_REVIEW"
  | "CLOSED";

/** Single-quote a value for inline SQL; NULL for undefined. */
function q(value: string | number | boolean | null | undefined): string {
  if (value === undefined || value === null) return "null";
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return `'${value.replace(/'/g, "''")}'`;
}

function interval(daysAgo: number): string {
  return `now() - make_interval(days => ${daysAgo})`;
}

export class Seed {
  readonly stamp = `e2e-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
  private customers: string[] = [];
  private n = 0;

  constructor(readonly tenantId: string) {}

  /** A unique, readable tag for names and numbers: `e2e-<stamp>-3`. */
  tag(): string {
    this.n += 1;
    return `${this.stamp}-${this.n}`;
  }

  customer(opts: { name?: string; terms?: string } = {}): { id: string; name: string } {
    const name = opts.name ?? `${this.tag()} Co`;
    const id = sql(
      `insert into customers (tenant_id, qbo_id, name, terms, synced_at)
       values (${q(this.tenantId)}, ${q(`c-${name}`)}, ${q(name)}, ${q(opts.terms ?? null)}, now())
       returning id`,
    );
    this.customers.push(id);
    return { id, name };
  }

  invoice(
    customerId: string,
    opts: {
      number?: string;
      amountCents: number;
      balanceCents?: number;
      dueDaysAgo: number;
      issuedDaysAgo?: number;
      poReference?: string | null;
      status?: string;
      qboId?: string;
    },
  ): { id: string; number: string } {
    const number = opts.number ?? this.tag();
    const balance = opts.balanceCents ?? opts.amountCents;
    const id = sql(
      `insert into invoices (tenant_id, customer_id, qbo_id, number, amount_cents, balance_cents,
                             issued_date, due_date, po_reference, status, synced_at)
       values (${q(this.tenantId)}, ${q(customerId)}, ${q(opts.qboId ?? `i-${number}`)}, ${q(number)},
               ${opts.amountCents}, ${balance},
               current_date - ${opts.issuedDaysAgo ?? opts.dueDaysAgo + 30}, current_date - ${opts.dueDaysAgo},
               ${q(opts.poReference ?? null)}, ${q(opts.status ?? (balance > 0 ? "Open" : "Paid"))}, now())
       returning id`,
    );
    return { id, number };
  }

  case(
    invoiceId: string,
    opts: {
      state?: CaseState;
      blockerType?: string;
      blockerConfidence?: number;
      evidence?: Array<{ entity: string; id: string; field: string; note: string }>;
      breakCount?: number;
      recoveredCents?: number;
      closedDaysAgo?: number;
    } = {},
  ): string {
    // The state guard trigger only lets `transition()` change `state`, so a
    // seeded case is INSERTED already in its state (never updated into it).
    return sql(
      `insert into collection_cases (tenant_id, invoice_id, state, blocker_type, blocker_confidence,
                                     evidence, break_count, recovered_cents, closed_at)
       values (${q(this.tenantId)}, ${q(invoiceId)}, ${q(opts.state ?? "NEW")}, ${q(opts.blockerType ?? null)},
               ${q(opts.blockerConfidence ?? null)}, ${q(JSON.stringify(opts.evidence ?? []))}::jsonb,
               ${opts.breakCount ?? 0}, ${opts.recoveredCents ?? 0},
               ${opts.closedDaysAgo === undefined ? "null" : interval(opts.closedDaysAgo)})
       returning id`,
    );
  }

  communication(
    caseId: string,
    opts: {
      direction: "outbound" | "inbound";
      draftBody?: string;
      sentBody?: string;
      classification?: string;
      confidence?: number;
      rejectReason?: string;
      bouncedDaysAgo?: number;
      occurredDaysAgo?: number;
      gmailMessageId?: string;
    },
  ): string {
    return sql(
      `insert into communications (tenant_id, case_id, direction, draft_body, sent_body, classification,
                                   classification_confidence, reject_reason, bounced_at, occurred_at,
                                   gmail_message_id)
       values (${q(this.tenantId)}, ${q(caseId)}, ${q(opts.direction)}, ${q(opts.draftBody ?? null)},
               ${q(opts.sentBody ?? null)}, ${q(opts.classification ?? null)}, ${q(opts.confidence ?? null)},
               ${q(opts.rejectReason ?? null)},
               ${opts.bouncedDaysAgo === undefined ? "null" : interval(opts.bouncedDaysAgo)},
               ${opts.occurredDaysAgo === undefined ? "now()" : interval(opts.occurredDaysAgo)},
               ${q(opts.gmailMessageId ?? null)})
       returning id`,
    );
  }

  /** A human's approved send, dated so attribution/cadence rules see it. */
  approval(
    caseId: string,
    communicationId: string,
    opts: { decidedBy: string; decidedDaysAgo?: number; wasEdited?: boolean },
  ): string {
    return sql(
      `insert into approvals (tenant_id, case_id, communication_id, action_type, decided_by, decided_at,
                              decision, was_edited)
       values (${q(this.tenantId)}, ${q(caseId)}, ${q(communicationId)}, 'send_email', ${q(opts.decidedBy)},
               ${interval(opts.decidedDaysAgo ?? 0)}, 'approved', ${q(opts.wasEdited ?? false)})
       returning id`,
    );
  }

  promise(
    caseId: string,
    opts: { amountCents: number; promisedDate: string; sourceCommunicationId: string; status?: string },
  ): string {
    return sql(
      `insert into promises_to_pay (tenant_id, case_id, amount_cents, promised_date,
                                    source_communication_id, status)
       values (${q(this.tenantId)}, ${q(caseId)}, ${opts.amountCents}, ${q(opts.promisedDate)},
               ${q(opts.sourceCommunicationId)}, ${q(opts.status ?? "open")})
       returning id`,
    );
  }

  dispute(caseId: string, reason: string): string {
    return sql(
      `insert into disputes (tenant_id, case_id, reason_claimed)
       values (${q(this.tenantId)}, ${q(caseId)}, ${q(reason)}) returning id`,
    );
  }

  payment(opts: {
    customerId?: string | null;
    amountCents: number;
    receivedDate: string;
    payload?: Record<string, unknown>;
  }): string {
    const qboId = `p-${this.tag()}`;
    return sql(
      `insert into payments (tenant_id, customer_id, qbo_id, amount_cents, received_date, payload, synced_at)
       values (${q(this.tenantId)}, ${q(opts.customerId ?? null)}, ${q(qboId)}, ${opts.amountCents},
               ${q(opts.receivedDate)}, ${q(JSON.stringify(opts.payload ?? { LinkedTxn: [] }))}::jsonb, now())
       returning id`,
    );
  }

  contact(
    customerId: string,
    opts: { email: string; isBilling?: boolean; bouncedDaysAgo?: number },
  ): string {
    return sql(
      `insert into contacts (tenant_id, customer_id, email, is_billing, bounced_at)
       values (${q(this.tenantId)}, ${q(customerId)}, ${q(opts.email)}, ${q(opts.isBilling ?? true)},
               ${opts.bouncedDaysAgo === undefined ? "null" : interval(opts.bouncedDaysAgo)})
       returning id`,
    );
  }

  document(
    opts: { caseId: string; customerId: string; filename: string; docType?: string; source?: string },
  ): string {
    return sql(
      `insert into documents (tenant_id, customer_id, case_id, source, doc_type, filename, content)
       values (${q(this.tenantId)}, ${q(opts.customerId)}, ${q(opts.caseId)}, ${q(opts.source ?? "email_attachment")},
               ${q(opts.docType ?? null)}, ${q(opts.filename)}, ${q(`${this.stamp} attachment body`)})
       returning id`,
    );
  }

  /** Queue a job for the REAL worker (polls every 5s, one job per tenant per pass). */
  job(kind: string, payload: Record<string, unknown> = {}): string {
    return sql(
      `insert into jobs (tenant_id, kind, payload)
       values (${q(this.tenantId)}, ${q(kind)}, ${q(JSON.stringify(payload))}::jsonb) returning id`,
    );
  }

  jobStatus(jobId: string): { status: string; last_error: string | null } {
    const [status, lastError] = sql(`select status, coalesce(last_error, '') from jobs where id = ${q(jobId)}`).split("|");
    return { status, last_error: lastError || null };
  }

  cleanup(): void {
    deleteSeededCustomers(this.customers);
    this.customers = [];
  }
}
