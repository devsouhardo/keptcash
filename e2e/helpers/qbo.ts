/**
 * Drives the REAL QuickBooks sandbox company from OUTSIDE the app, the way a
 * bookkeeper working in QuickBooks would: creates the customer, the overdue
 * invoice and the payment that the acceptance scenario (#37, planning pack
 * §17) then expects the product to import, chase, match and close.
 *
 * Mirrors `helpers/gmail.ts`: reuses the backend's own Intuit app
 * (`QBO_CLIENT_ID` / `QBO_CLIENT_SECRET`, already required for
 * `/integrations/qbo/connect`), the shared sandbox realm
 * (`E2E_QBO_SANDBOX_REALM_ID`) and one new credential,
 * `E2E_QBO_REFRESH_TOKEN` — a refresh token for that sandbox company minted
 * once via Intuit's OAuth playground and stored in Doppler/CI secrets like
 * every other e2e credential. It is deliberately a separate grant from the
 * tenant's connection in `integrations` (Fernet-encrypted, server-side): the
 * spec must never reach into the app's own credentials.
 *
 * Same endpoints and headers the backend's `connectors/qbo_sync.py` uses (no
 * minorversion pin there, none here). Money crosses the wire as decimal
 * strings; every value in this module is integer cents until that boundary.
 */

const QBO_TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer";
const QBO_SANDBOX_API_URL = "https://sandbox-quickbooks.api.intuit.com";

export interface QboSandboxCredentials {
  clientId: string;
  clientSecret: string;
  refreshToken: string;
  realmId: string;
}

export function requireQboSandboxCredentials(): QboSandboxCredentials {
  if (process.env.QBO_ENVIRONMENT && process.env.QBO_ENVIRONMENT !== "sandbox") {
    throw new Error(
      `REFUSING TO RUN: QBO_ENVIRONMENT is '${process.env.QBO_ENVIRONMENT}', not 'sandbox'. ` +
        "E2e must never touch a production QuickBooks company.",
    );
  }
  const clientId = process.env.QBO_CLIENT_ID;
  const clientSecret = process.env.QBO_CLIENT_SECRET;
  const realmId = process.env.E2E_QBO_SANDBOX_REALM_ID;
  const refreshToken = process.env.E2E_QBO_REFRESH_TOKEN;
  const missing = [
    !clientId && "QBO_CLIENT_ID",
    !clientSecret && "QBO_CLIENT_SECRET",
    !realmId && "E2E_QBO_SANDBOX_REALM_ID",
    !refreshToken && "E2E_QBO_REFRESH_TOKEN",
  ].filter((name): name is string => typeof name === "string");
  if (!clientId || !clientSecret || !realmId || !refreshToken) {
    throw new Error(
      `QBO sandbox e2e needs ${missing.join(", ")}. E2E_QBO_REFRESH_TOKEN is a refresh ` +
        "token for the SANDBOX COMPANY, minted via Intuit's OAuth playground for the same " +
        "app as QBO_CLIENT_ID (distinct from the tenant's connection in `integrations`); " +
        "see docs/TESTING.md.",
    );
  }
  return { clientId, clientSecret, refreshToken, realmId };
}

export interface QboSession {
  accessToken: string;
  realmId: string;
}

/**
 * Mints an access token from the e2e refresh token. Intuit rotates refresh
 * tokens: when the reply carries a different one, the OLD value keeps working
 * only for a grace window, so the operator is told (never the value itself)
 * to update the secret before the next run.
 */
export async function qboSession(creds: QboSandboxCredentials): Promise<QboSession> {
  const basic = Buffer.from(`${creds.clientId}:${creds.clientSecret}`).toString("base64");
  const res = await fetch(QBO_TOKEN_URL, {
    method: "POST",
    headers: {
      Authorization: `Basic ${basic}`,
      Accept: "application/json",
      "Content-Type": "application/x-www-form-urlencoded",
    },
    body: new URLSearchParams({ grant_type: "refresh_token", refresh_token: creds.refreshToken }),
  });
  if (!res.ok) {
    throw new Error(`QBO sandbox token refresh failed: ${res.status} ${await res.text()}`);
  }
  const body = (await res.json()) as { access_token?: string; refresh_token?: string };
  if (!body.access_token) {
    throw new Error("QBO sandbox token refresh omitted access_token");
  }
  if (body.refresh_token && body.refresh_token !== creds.refreshToken) {
    console.warn(
      "QBO rotated the e2e refresh token: update E2E_QBO_REFRESH_TOKEN in Doppler/CI " +
        "secrets before the previous value expires (value intentionally not printed).",
    );
  }
  return { accessToken: body.access_token, realmId: creds.realmId };
}

type QboEntity = { Id: string; SyncToken: string };
export interface QboRef {
  id: string;
  syncToken: string;
}

async function qboPost<T>(session: QboSession, path: string, body: unknown): Promise<T> {
  const url = `${QBO_SANDBOX_API_URL}/v3/company/${encodeURIComponent(session.realmId)}/${path}`;
  const res = await fetch(url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${session.accessToken}`,
      Accept: "application/json",
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    throw new Error(`QBO sandbox ${path} failed: ${res.status} ${await res.text()}`);
  }
  return (await res.json()) as T;
}

async function qboQuery<T>(session: QboSession, entity: string, where: string): Promise<T[]> {
  const url =
    `${QBO_SANDBOX_API_URL}/v3/company/${encodeURIComponent(session.realmId)}/query?` +
    new URLSearchParams({ query: `select * from ${entity} ${where}` }).toString();
  const res = await fetch(url, {
    headers: { Authorization: `Bearer ${session.accessToken}`, Accept: "application/json" },
  });
  if (!res.ok) {
    throw new Error(`QBO sandbox query failed: ${res.status} ${await res.text()}`);
  }
  const body = (await res.json()) as { QueryResponse?: Record<string, T[] | undefined> };
  return body.QueryResponse?.[entity] ?? [];
}

/** Current SyncToken: QBO bumps it on every write (applying a payment bumps
 * the invoice's), and a stale token makes the next update fail. */
async function fresh(session: QboSession, entity: string, id: string): Promise<QboRef> {
  const [row] = await qboQuery<QboEntity>(session, entity, `where Id = '${id}'`);
  if (!row) throw new Error(`${entity} ${id} not found`);
  return ref(row);
}

function ref(entity: QboEntity): QboRef {
  return { id: entity.Id, syncToken: entity.SyncToken };
}

/** Integer cents → the decimal string QBO's JSON expects. */
function amount(cents: number): string {
  if (!Number.isInteger(cents) || cents <= 0) throw new Error(`invalid cents: ${cents}`);
  return `${Math.floor(cents / 100)}.${String(cents % 100).padStart(2, "0")}`;
}

/** Creates a customer whose primary email is the recipient the app will
 * chase — the sync mirrors it into `contacts` as the billing contact. */
export async function createQboCustomer(
  session: QboSession,
  input: { name: string; email: string },
): Promise<QboRef> {
  const body = await qboPost<{ Customer: QboEntity }>(session, "customer", {
    DisplayName: input.name,
    PrimaryEmailAddr: { Address: input.email },
  });
  return ref(body.Customer);
}

/** An invoice the opener will treat as overdue: `dueDate` must be further in
 * the past than the tenant's `min_days_overdue` (default 3).
 *
 * `poReference` is required, not optional: `backend/app/engine/diagnose.py`'s
 * deterministic rule engine fires a "missing_po" diagnosis (actor "system")
 * before the LLM path ever runs whenever the invoice carries no PO
 * reference, which would silently steer any caller expecting a generic
 * LLM-diagnosed "forgetfulness" scenario onto the wrong blocker/actor
 * entirely. Invoice has no top-level PO field in the real QBO API — a PO
 * number lives in one of the three legacy custom fields (DefinitionId
 * "1"/"2"/"3"; confirmed live against the sandbox that the API accepts a
 * write to slot 1 regardless of whether Settings > Sales shows it enabled),
 * matching `backend/app/connectors/qbo_sync.py`'s `_po_reference`.
 */
export async function createOverdueQboInvoice(
  session: QboSession,
  input: {
    customerId: string;
    docNumber: string;
    amountCents: number;
    txnDate: string;
    dueDate: string;
    poReference: string;
  },
): Promise<QboRef> {
  const [item] = await qboQuery<{ Id: string }>(session, "Item", "where Type = 'Service' maxresults 1");
  if (!item) {
    throw new Error("QBO sandbox has no Service item to bill against; create one in the company");
  }
  const body = await qboPost<{ Invoice: QboEntity }>(session, "invoice", {
    CustomerRef: { value: input.customerId },
    DocNumber: input.docNumber,
    TxnDate: input.txnDate,
    DueDate: input.dueDate,
    CustomField: [
      { DefinitionId: "1", Name: "PO Number", Type: "StringType", StringValue: input.poReference },
    ],
    Line: [
      {
        Amount: amount(input.amountCents),
        DetailType: "SalesItemLineDetail",
        SalesItemLineDetail: { ItemRef: { value: item.Id } },
      },
    ],
  });
  return ref(body.Invoice);
}

/** A payment applied to exactly that invoice (`LinkedTxn`), which is the
 * linkage the exact matcher (#31) settles on. */
export async function createQboPayment(
  session: QboSession,
  input: { customerId: string; invoiceId: string; amountCents: number; txnDate: string },
): Promise<QboRef> {
  const body = await qboPost<{ Payment: QboEntity }>(session, "payment", {
    CustomerRef: { value: input.customerId },
    TotalAmt: amount(input.amountCents),
    TxnDate: input.txnDate,
    Line: [
      {
        Amount: amount(input.amountCents),
        LinkedTxn: [{ TxnId: input.invoiceId, TxnType: "Invoice" }],
      },
    ],
  });
  return ref(body.Payment);
}

export interface QboArtifacts {
  customer?: QboRef;
  invoice?: QboRef;
  payment?: QboRef;
  /** A prior, already-settled invoice+payment seeded so the LLM diagnosis
   * step sees a real payment track record instead of a blank-slate customer
   * (see acceptance.spec.ts step 1). Cleaned up the same way as the main
   * invoice/payment, just first since nothing else depends on them. */
  historyInvoice?: QboRef;
  historyPayment?: QboRef;
}

/**
 * Best-effort sandbox hygiene, in dependency order: delete the payment, void
 * the invoice, deactivate the customer (QBO never deletes customers). Each
 * failure is logged and skipped — unique `e2e-<timestamp>` names already
 * isolate runs, so leftovers cost nothing but clutter.
 */
export async function cleanupQboArtifacts(session: QboSession, made: QboArtifacts): Promise<void> {
  const attempt = async (label: string, run: () => Promise<unknown>) => {
    try {
      await run();
    } catch (error) {
      console.warn(`QBO cleanup: ${label} skipped — ${(error as Error).message}`);
    }
  };
  if (made.historyPayment) {
    const { id, syncToken } = made.historyPayment;
    await attempt("delete history payment", () =>
      qboPost(session, "payment?operation=delete", { Id: id, SyncToken: syncToken }),
    );
  }
  if (made.historyInvoice) {
    const invoiceId = made.historyInvoice.id;
    await attempt("void history invoice", async () => {
      const { id, syncToken } = await fresh(session, "Invoice", invoiceId);
      await qboPost(session, "invoice?operation=void", { Id: id, SyncToken: syncToken });
    });
  }
  if (made.payment) {
    const { id, syncToken } = made.payment;
    await attempt("delete payment", () =>
      qboPost(session, "payment?operation=delete", { Id: id, SyncToken: syncToken }),
    );
  }
  if (made.invoice) {
    const invoiceId = made.invoice.id;
    await attempt("void invoice", async () => {
      const { id, syncToken } = await fresh(session, "Invoice", invoiceId);
      await qboPost(session, "invoice?operation=void", { Id: id, SyncToken: syncToken });
    });
  }
  if (made.customer) {
    const customerId = made.customer.id;
    await attempt("deactivate customer", async () => {
      const { id, syncToken } = await fresh(session, "Customer", customerId);
      await qboPost(session, "customer", { Id: id, SyncToken: syncToken, sparse: true, Active: false });
    });
  }
}
