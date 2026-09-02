"""QuickBooks Online customer and invoice synchronization."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx
import psycopg

from ..queue import Job
from . import qbo as qbo_connector
from .qbo import QBORequestError, _decrypt_tokens, qbo_access_token, qbo_api_base_url


class QBOSyncError(QBORequestError):
    """Raised when a QBO sync response cannot be safely applied."""


class QBORateLimitError(QBOSyncError):
    """Raised for QBO throttling so the worker queue can retry with backoff."""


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


def _json_response(response: httpx.Response, entity: str) -> list[dict[str, object]]:
    if response.status_code == 429:
        # Let process_one() pass this through retry_or_fail(), whose queue
        # backoff is the single retry policy for all worker jobs.
        raise QBORateLimitError("QBO API rate limited the sync")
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
    elif last_sync_at is not None:
        qbo_timestamp = _qbo_time(last_sync_at)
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
    po_reference = _optional_text(row.get("PONumber"))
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
    return found[0]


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
    """Sync changed customers and invoices for one tenant-scoped worker job."""

    tenant_id = job.tenant_id
    integration = conn.execute(
        """
        select last_sync_at
        from integrations
        where tenant_id = %s and provider = 'qbo' and status = 'connected'
        """,
        (tenant_id,),
    ).fetchone()
    if integration is None:
        # A queued job can outlive a disconnect; it is no longer actionable.
        return
    last_sync_at = integration[0]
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

    conn.execute(
        """
        update integrations
        set last_sync_at = %s
        where tenant_id = %s and provider = 'qbo' and status = 'connected'
        """,
        (synced_at, tenant_id),
    )
