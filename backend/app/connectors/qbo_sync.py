"""QuickBooks Online customer and invoice synchronization."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx
import psycopg
from psycopg.types.json import Jsonb

from ..audit import audit
from ..queue import Job
from ..tenancy import tenant_connection
from . import qbo as qbo_connector
from .qbo import QBORequestError, _decrypt_tokens, qbo_access_token, qbo_api_base_url


class QBOSyncError(QBORequestError):
    """Raised when a QBO sync response cannot be safely applied."""


class QBORateLimitError(QBOSyncError):
    """Raised for QBO throttling so the worker queue can retry with backoff."""


QBO_SYNC_LOOKBACK = timedelta(minutes=5)


def decimal_to_cents(value: Decimal | int | str) -> int:
    """Convert a QBO decimal amount to cents without passing through float."""

    if isinstance(value, bool):
        raise QBOSyncError("QBO money value is invalid")
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
        scaled = amount * Decimal(100)
        if not scaled.is_finite() or scaled != scaled.to_integral_value():
            raise QBOSyncError("QBO money value is not an exact number of cents")
        return int(scaled)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise QBOSyncError("QBO money value is invalid") from exc


def _qbo_time(value: datetime | None) -> str | None:
    if value is None:
        return None
    normalized = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return normalized.strftime("%Y-%m-%dT%H:%M:%SZ")


def _qbo_literal(value: str) -> str:
    """Escape a value embedded in the QBO SQL-like query language."""

    return value.replace("'", "''")


def _required_text(value: object) -> str:
    if isinstance(value, str) and value:
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    raise QBOSyncError("QBO response omitted a required text field")


def _optional_text(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return None


def _date(value: object) -> date:
    raw = _required_text(value)
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise QBOSyncError("QBO response contained an invalid date") from exc


def _throttle_message(response: httpx.Response) -> str:
    """Build a self-explanatory 429 message from what Intuit actually sent.

    `sync_health.last_error` (and `services.spec.ts`'s SLA failure) render
    this verbatim, so folding in Intuit's own fault detail and any
    `Retry-After` tells a human "sandbox throttle, not a regression" without
    them needing to dig through worker logs.
    """

    detail = None
    try:
        errors = response.json().get("fault", {}).get("error") or []
        if errors and isinstance(errors[0], dict):
            detail = errors[0].get("message")
    except ValueError:
        pass
    message = "QBO API rate limited the sync"
    if detail:
        message += f" ({detail})"
    retry_after = response.headers.get("Retry-After")
    if retry_after:
        message += f"; retry after {retry_after}s"
    return message


def _json_response(response: httpx.Response, entity: str) -> list[dict[str, object]]:
    if response.status_code == 429:
        # Let process_one() pass this through retry_or_fail(), whose queue
        # backoff is the single retry policy for all worker jobs.
        raise QBORateLimitError(_throttle_message(response))
    if response.status_code >= 400:
        raise QBOSyncError("QBO API rejected the sync request")
    try:
        payload = json.loads(response.content, parse_float=Decimal)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise QBOSyncError("QBO API returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise QBOSyncError("QBO API returned an invalid response")
    query_response = payload.get("QueryResponse")
    if not isinstance(query_response, dict):
        raise QBOSyncError("QBO API response omitted QueryResponse")
    rows = query_response.get(entity, [])
    if rows is None:
        return []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise QBOSyncError("QBO API response contained invalid records")
    return rows


def _query(
    client: httpx.Client,
    realm_id: str,
    entity: str,
    last_sync_at: datetime | None,
    where_id: str | None = None,
) -> list[dict[str, object]]:
    query = f"select * from {entity}"
    if where_id is not None:
        query += f" where Id = '{_qbo_literal(where_id)}'"
        # QBO hides deactivated entities from every query, a lookup by Id
        # included. Deactivating an old customer is routine in QuickBooks and
        # does nothing to their invoices, so without this the backfill below
        # cannot resolve them and one retired customer fails the whole sync.
        # Only Customer carries `Active`; naming it on an entity that doesn't
        # is a query error, so the clause stays scoped to the one that has it.
        if entity == "Customer":
            query += " and Active in (true, false)"
    elif last_sync_at is not None:
        # QBO's query endpoint is eventually consistent after writes. Re-read
        # a small overlap so a successful empty run cannot strand a row whose
        # LastUpdatedTime falls just before the bookkeeping cursor.
        qbo_timestamp = _qbo_time(last_sync_at - QBO_SYNC_LOOKBACK)
        assert qbo_timestamp is not None
        query += f" where MetaData.LastUpdatedTime > '{qbo_timestamp}'"
    url = f"{qbo_api_base_url().rstrip('/')}/v3/company/{quote(realm_id, safe='')}/query"
    try:
        response = client.get(
            url,
            params={"query": query},
        )
    except httpx.HTTPError as exc:
        raise QBOSyncError("QBO API request failed") from exc
    return _json_response(response, entity)


def _customer_values(row: Mapping[str, object]) -> tuple[str, str, str | None]:
    qbo_id = _required_text(row.get("Id"))
    name = next(
        (
            _optional_text(row.get(field))
            for field in ("DisplayName", "CompanyName", "FullyQualifiedName")
            if _optional_text(row.get(field)) is not None
        ),
        None,
    )
    if name is None:
        raise QBOSyncError("QBO customer omitted a name")
    terms_value = row.get("SalesTermRef")
    terms: str | None = None
    if isinstance(terms_value, Mapping):
        terms = _optional_text(terms_value.get("name")) or _optional_text(terms_value.get("value"))
    else:
        terms = _optional_text(terms_value)
    return qbo_id, name, terms


def _primary_email(row: Mapping[str, object]) -> str | None:
    email_ref = row.get("PrimaryEmailAddr")
    if not isinstance(email_ref, Mapping):
        return None
    return _optional_text(email_ref.get("Address"))


# Invoice has no top-level PO field. A PO number is carried in one of the
# three LEGACY custom fields (Settings > Sales > Custom fields in the QBO
# UI), keyed by DefinitionId "1"/"2"/"3" on the invoice's own CustomField
# array — those are the only custom fields the Accounting API guarantees
# back on a transaction (a company's newer, non-legacy custom fields never
# appear in this response at all). A company with none of the three enabled
# legitimately has no discoverable PO reference for any invoice.
_LEGACY_CUSTOM_FIELD_IDS = frozenset({"1", "2", "3"})


def _po_reference(row: Mapping[str, object]) -> str | None:
    custom_fields = row.get("CustomField")
    if not isinstance(custom_fields, list):
        return None
    for field in custom_fields:
        if not isinstance(field, Mapping):
            continue
        if field.get("DefinitionId") not in _LEGACY_CUSTOM_FIELD_IDS:
            continue
        value = _optional_text(field.get("StringValue"))
        if value is not None:
            return value
    return None


def _invoice_values(
    row: Mapping[str, object],
) -> tuple[str, str, str, int, int, date, date, str | None, str]:
    qbo_id = _required_text(row.get("Id"))
    customer_ref = row.get("CustomerRef")
    if not isinstance(customer_ref, Mapping):
        raise QBOSyncError("QBO invoice omitted its customer")
    customer_qbo_id = _required_text(customer_ref.get("value"))
    number = _required_text(row.get("DocNumber"))
    total_cents = decimal_to_cents(row.get("TotalAmt"))
    balance_cents = decimal_to_cents(row.get("Balance"))
    issued_date = _date(row.get("TxnDate"))
    due_date = _date(row.get("DueDate"))
    po_reference = _po_reference(row)
    status = next(
        (
            _optional_text(row.get(field))
            for field in ("Status", "TxnStatus", "EmailStatus")
            if _optional_text(row.get(field)) is not None
        ),
        "Unknown",
    )
    return (
        qbo_id,
        customer_qbo_id,
        number,
        total_cents,
        balance_cents,
        issued_date,
        due_date,
        po_reference,
        status,
    )


def _upsert_customer(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    row: Mapping[str, object],
    synced_at: datetime,
) -> UUID:
    qbo_id, name, terms = _customer_values(row)
    conn.execute(
        """
        insert into customers (tenant_id, qbo_id, name, terms, synced_at)
        values (%s, %s, %s, %s, %s)
        on conflict (tenant_id, qbo_id) do update
          set name = excluded.name, terms = excluded.terms, synced_at = excluded.synced_at
          where customers.name is distinct from excluded.name
             or customers.terms is distinct from excluded.terms
        """,
        (tenant_id, qbo_id, name, terms, synced_at),
    )
    found = conn.execute(
        "select id from customers where tenant_id = %s and qbo_id = %s",
        (tenant_id, qbo_id),
    ).fetchone()
    if found is None or not isinstance(found[0], UUID):
        raise QBOSyncError("QBO customer could not be stored")
    customer_id = found[0]
    _upsert_contact(conn, tenant_id, customer_id, name, row)
    return customer_id


def _upsert_contact(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    customer_id: UUID,
    name: str,
    row: Mapping[str, object],
) -> None:
    """Populate the billing contact from QBO's primary email, if given.

    `email` is the row's identity: it never changes, so a resync only
    refreshes `name`. `is_billing` and `bounced_at` are not owned by sync
    once set — in particular a resync must never clear a real bounce flag
    recorded by gmail_bounce.py (#53).
    """

    email = _primary_email(row)
    if email is None:
        return
    conn.execute(
        """
        insert into contacts (tenant_id, customer_id, email, name, is_billing)
        values (%s, %s, %s, %s, true)
        on conflict (tenant_id, customer_id, email) do update
          set name = excluded.name
          where contacts.name is distinct from excluded.name
        """,
        (tenant_id, customer_id, email, name),
    )


def _local_customer(
    conn: psycopg.Connection[Any], tenant_id: UUID, qbo_id: str
) -> UUID | None:
    found = conn.execute(
        "select id from customers where tenant_id = %s and qbo_id = %s",
        (tenant_id, qbo_id),
    ).fetchone()
    if found is None:
        return None
    if not isinstance(found[0], UUID):
        raise QBOSyncError("Stored QBO customer has an invalid id")
    return found[0]


def _upsert_invoice(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    customer_id: UUID,
    row: Mapping[str, object],
    synced_at: datetime,
) -> None:
    (
        qbo_id,
        _customer_qbo_id,
        number,
        amount_cents,
        balance_cents,
        issued_date,
        due_date,
        po_reference,
        status,
    ) = _invoice_values(row)
    conn.execute(
        """
        insert into invoices (
          tenant_id, customer_id, qbo_id, number, amount_cents, balance_cents,
          issued_date, due_date, po_reference, status, synced_at
        )
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        on conflict (tenant_id, qbo_id) do update
          set customer_id = excluded.customer_id,
              number = excluded.number,
              amount_cents = excluded.amount_cents,
              balance_cents = excluded.balance_cents,
              issued_date = excluded.issued_date,
              due_date = excluded.due_date,
              po_reference = excluded.po_reference,
              status = excluded.status,
              synced_at = excluded.synced_at
          where invoices.customer_id is distinct from excluded.customer_id
             or invoices.number is distinct from excluded.number
             or invoices.amount_cents is distinct from excluded.amount_cents
             or invoices.balance_cents is distinct from excluded.balance_cents
             or invoices.issued_date is distinct from excluded.issued_date
             or invoices.due_date is distinct from excluded.due_date
             or invoices.po_reference is distinct from excluded.po_reference
             or invoices.status is distinct from excluded.status
        """,
        (
            tenant_id,
            customer_id,
            qbo_id,
            number,
            amount_cents,
            balance_cents,
            issued_date,
            due_date,
            po_reference,
            status,
            synced_at,
        ),
    )


def _payment_values(
    row: Mapping[str, object],
) -> tuple[str, str, int, date, dict[str, object]]:
    qbo_id = _required_text(row.get("Id"))
    customer_ref = row.get("CustomerRef")
    if not isinstance(customer_ref, Mapping):
        raise QBOSyncError("QBO payment is missing its customer reference")
    customer_qbo_id = _required_text(customer_ref.get("value"))
    amount_cents = decimal_to_cents(row.get("TotalAmt"))
    received_date = _date(row.get("TxnDate"))
    # QBO links a payment to the invoices it settles. Mirror that linkage for
    # the matcher (#31); matching is explicitly NOT done here.
    lines = row.get("Line")
    linked: list[dict[str, object]] = []
    if isinstance(lines, list):
        for line in lines:
            if not isinstance(line, Mapping):
                continue
            txns = line.get("LinkedTxn")
            if not isinstance(txns, list):
                continue
            for txn in txns:
                if isinstance(txn, Mapping):
                    linked.append(dict(txn))
    return qbo_id, customer_qbo_id, amount_cents, received_date, {"LinkedTxn": linked}


def _credit_note_values(
    row: Mapping[str, object],
) -> tuple[str, str, int, str | None, date]:
    qbo_id = _required_text(row.get("Id"))
    customer_ref = row.get("CustomerRef")
    if not isinstance(customer_ref, Mapping):
        raise QBOSyncError("QBO credit memo is missing its customer reference")
    customer_qbo_id = _required_text(customer_ref.get("value"))
    amount_cents = decimal_to_cents(row.get("TotalAmt"))
    reason = _optional_text(row.get("PrivateNote"))
    issued_date = _date(row.get("TxnDate"))
    return qbo_id, customer_qbo_id, amount_cents, reason, issued_date


def _upsert_payment(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    customer_id: UUID | None,
    row: Mapping[str, object],
    synced_at: datetime,
) -> None:
    qbo_id, _customer_qbo_id, amount_cents, received_date, payload = _payment_values(row)
    conn.execute(
        """
        insert into payments (
          tenant_id, customer_id, qbo_id, amount_cents, received_date, payload, synced_at
        )
        values (%s, %s, %s, %s, %s, %s, %s)
        on conflict (tenant_id, qbo_id) do update
          set customer_id = excluded.customer_id,
              amount_cents = excluded.amount_cents,
              received_date = excluded.received_date,
              payload = excluded.payload,
              synced_at = excluded.synced_at
          where payments.customer_id is distinct from excluded.customer_id
             or payments.amount_cents is distinct from excluded.amount_cents
             or payments.received_date is distinct from excluded.received_date
             or payments.payload is distinct from excluded.payload
        """,
        (tenant_id, customer_id, qbo_id, amount_cents, received_date, Jsonb(payload), synced_at),
    )


def _upsert_credit_note(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    customer_id: UUID | None,
    row: Mapping[str, object],
    synced_at: datetime,
) -> None:
    qbo_id, _customer_qbo_id, amount_cents, reason, issued_date = _credit_note_values(row)
    conn.execute(
        """
        insert into credit_notes (
          tenant_id, customer_id, qbo_id, amount_cents, reason, issued_date, synced_at
        )
        values (%s, %s, %s, %s, %s, %s, %s)
        on conflict (tenant_id, qbo_id) do update
          set customer_id = excluded.customer_id,
              amount_cents = excluded.amount_cents,
              reason = excluded.reason,
              issued_date = excluded.issued_date,
              synced_at = excluded.synced_at
          where credit_notes.customer_id is distinct from excluded.customer_id
             or credit_notes.amount_cents is distinct from excluded.amount_cents
             or credit_notes.reason is distinct from excluded.reason
             or credit_notes.issued_date is distinct from excluded.issued_date
        """,
        (tenant_id, customer_id, qbo_id, amount_cents, reason, issued_date, synced_at),
    )


def _write_sync_health(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    *,
    run_at: datetime,
    counts: Mapping[str, int] | None = None,
    error: str | None = None,
) -> None:
    """Record the outcome of a sync run.

    Errors are stored verbatim — the sync-health screen (#14) renders them.
    """
    health: dict[str, object] = {
        "last_run_at": run_at.isoformat(),
        "counts": dict(counts or {}),
        "last_error": error,
    }
    if error is None:
        health["last_success_at"] = run_at.isoformat()
    conn.execute(
        """
        update integrations
        set sync_health = coalesce(sync_health, '{}'::jsonb) || %s::jsonb
        where tenant_id = %s and provider = 'qbo'
        """,
        (Jsonb(health), tenant_id),
    )


def _realm_id(conn: psycopg.Connection[Any], tenant_id: UUID) -> str:
    row = conn.execute(
        """
        select oauth_tokens
        from integrations
        where tenant_id = %s and provider = 'qbo' and status = 'connected'
        """,
        (tenant_id,),
    ).fetchone()
    if row is None:
        raise QBOSyncError("QBO is not connected")
    tokens = _decrypt_tokens(row[0])
    realm_id = _optional_text(tokens.get("realm_id"))
    if realm_id is None:
        raise QBOSyncError("QBO connection omitted realm id")
    return realm_id


def qbo_sync(conn: psycopg.Connection[Any], job: Job) -> None:
    """Sync one tenant's QBO data, recording the outcome in sync_health.

    Failures are written to `sync_health.last_error` verbatim (the sync-health
    screen renders them) and then re-raised, so the worker queue's retry
    machinery stays the single retry policy.
    """

    try:
        _run_qbo_sync(conn, job)
    except Exception as error:
        # On its OWN connection, deliberately. A record *about* a failed
        # transaction cannot live *inside* it: the worker runs each handler in a
        # savepoint (worker.py) so a handler that raises leaves none of its
        # writes behind, and this diagnostic would be rolled back with the work
        # it describes. Committing it separately is what keeps the Integrations
        # screen and services.spec.ts able to say why the sync failed.
        with tenant_connection(job.tenant_id) as health_conn:
            _write_sync_health(
                health_conn,
                job.tenant_id,
                run_at=datetime.now(UTC),
                error=f"{type(error).__name__}: {error}",
            )
        raise


def _run_qbo_sync(conn: psycopg.Connection[Any], job: Job) -> None:
    """Sync changed customers, invoices, payments and credit memos."""

    tenant_id = job.tenant_id
    integration = conn.execute(
        """
        select id, last_sync_at
        from integrations
        where tenant_id = %s and provider = 'qbo' and status = 'connected'
        """,
        (tenant_id,),
    ).fetchone()
    if integration is None:
        # A queued job can outlive a disconnect; it is no longer actionable.
        return
    integration_id, last_sync_at = integration
    if last_sync_at is not None and not isinstance(last_sync_at, datetime):
        raise QBOSyncError("QBO integration has an invalid sync timestamp")

    realm_id = _realm_id(conn, tenant_id)
    access_token = qbo_access_token(tenant_id)
    synced_at = datetime.now(UTC)
    customer_ids: dict[str, UUID] = {}

    with httpx.Client(
        transport=qbo_connector._http_transport,
        timeout=10.0,
        headers={
            "Authorization": f"Bearer {access_token}",
            # QBO's /query endpoint answers in XML unless JSON is requested.
            "Accept": "application/json",
        },
    ) as client:
        customers = _query(client, realm_id, "Customer", last_sync_at)
        invoices = _query(client, realm_id, "Invoice", last_sync_at)
        payments = _query(client, realm_id, "Payment", last_sync_at)
        credit_notes = _query(client, realm_id, "CreditMemo", last_sync_at)
        customer_rows: dict[str, dict[str, object]] = {}
        local_customer_ids: dict[str, UUID] = {}
        for customer in customers:
            qbo_id, _name, _terms = _customer_values(customer)
            customer_rows[qbo_id] = customer

        for invoice in invoices:
            (
                _invoice_id,
                customer_qbo_id,
                _number,
                _amount_cents,
                _balance_cents,
                _issued_date,
                _due_date,
                _po_reference,
                _status,
            ) = _invoice_values(invoice)
            if customer_qbo_id in customer_rows or customer_qbo_id in local_customer_ids:
                continue
            local_customer_id = _local_customer(conn, tenant_id, customer_qbo_id)
            if local_customer_id is not None:
                local_customer_ids[customer_qbo_id] = local_customer_id
                continue
            fetched = _query(
                client,
                realm_id,
                "Customer",
                None,
                where_id=customer_qbo_id,
            )
            if not fetched:
                raise QBOSyncError("QBO invoice references an unknown customer")
            fetched_qbo_id, _name, _terms = _customer_values(fetched[0])
            if fetched_qbo_id != customer_qbo_id:
                raise QBOSyncError("QBO returned the wrong customer for an invoice")
            customer_rows[customer_qbo_id] = fetched[0]

        for qbo_id, customer in customer_rows.items():
            customer_ids[qbo_id] = _upsert_customer(conn, tenant_id, customer, synced_at)
        customer_ids.update(local_customer_ids)

        for invoice in invoices:
            (
                _invoice_id,
                customer_qbo_id,
                _number,
                _amount_cents,
                _balance_cents,
                _issued_date,
                _due_date,
                _po_reference,
                _status,
            ) = _invoice_values(invoice)
            customer_id = customer_ids.get(customer_qbo_id)
            if customer_id is None:
                raise QBOSyncError("QBO invoice customer was not resolved")
            _upsert_invoice(conn, tenant_id, customer_id, invoice, synced_at)

        for payment in payments:
            _, customer_qbo_id, _, _, _ = _payment_values(payment)
            customer_id = customer_ids.get(customer_qbo_id) or _local_customer(
                conn, tenant_id, customer_qbo_id
            )
            _upsert_payment(conn, tenant_id, customer_id, payment, synced_at)

        for credit_note in credit_notes:
            _, customer_qbo_id, _, _, _ = _credit_note_values(credit_note)
            customer_id = customer_ids.get(customer_qbo_id) or _local_customer(
                conn, tenant_id, customer_qbo_id
            )
            _upsert_credit_note(conn, tenant_id, customer_id, credit_note, synced_at)

    conn.execute(
        """
        update integrations
        set last_sync_at = %s
        where tenant_id = %s and provider = 'qbo' and status = 'connected'
        """,
        (synced_at, tenant_id),
    )
    counts = {
        "customers": len(customer_rows),
        "invoices": len(invoices),
        "payments": len(payments),
        "credit_notes": len(credit_notes),
    }
    _write_sync_health(conn, tenant_id, run_at=synced_at, counts=counts)
    # sync_health is overwritten each run; the audit row is the durable trace
    # a case history reconstruction (#36) starts from.
    audit(
        conn,
        "system",
        None,
        "qbo_synced",
        "integration",
        integration_id,
        after={"synced_at": synced_at.isoformat(), "counts": counts},
    )
