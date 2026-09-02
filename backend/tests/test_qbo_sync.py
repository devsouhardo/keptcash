"""TDD coverage for the QuickBooks Online customer and invoice sync."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from cryptography.fernet import Fernet

from app.migrate import run
from app.queue import Job
from app.tenancy import admin_connection, tenant_connection

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")


def _db_reachable() -> bool:
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=2) as conn:
            conn.execute("select 1")
        return True
    except psycopg.Error:
        return False


pytestmark = pytest.mark.skipif(
    not _db_reachable(),
    reason=f"DATABASE_URL ({DATABASE_URL}) is unreachable; start it with scripts/dev-local.sh up",
)


def _customer(qbo_id: str = "customer-1", name: str = "Acme Manufacturing") -> dict[str, Any]:
    return {
        "Id": qbo_id,
        "DisplayName": name,
        "SalesTermRef": {"value": "Net 30"},
        "MetaData": {"LastUpdatedTime": "2026-08-31T10:00:00-07:00"},
    }


def _invoice(
    qbo_id: str = "invoice-1",
    customer_id: str = "customer-1",
    balance: str = "74500.00",
) -> dict[str, Any]:
    return {
        "Id": qbo_id,
        "CustomerRef": {"value": customer_id},
        "DocNumber": "INV-1001",
        "TotalAmt": "74500.00",
        "Balance": balance,
        "TxnDate": "2026-08-01",
        "DueDate": "2026-08-31",
        "PONumber": "PO-7788",
        "Status": "Overdue",
        "MetaData": {"LastUpdatedTime": "2026-08-31T10:00:00-07:00"},
    }


def _response(entity: str, rows: list[dict[str, Any]]) -> httpx.Response:
    return httpx.Response(200, json={"QueryResponse": {entity: rows}})


def _job(tenant_id: UUID) -> Job:
    return Job(
        id=uuid4(),
        tenant_id=tenant_id,
        kind="qbo_sync",
        payload={},
        run_at=datetime.now(UTC),
        claimed_at=datetime.now(UTC),
        finished_at=None,
        attempts=1,
        last_error=None,
        status="running",
    )


@pytest.fixture
def qbo_sync_fixture(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    run(DATABASE_URL)
    tenant_id = uuid4()
    encryption_key = Fernet.generate_key()
    monkeypatch.setenv("APP_ENCRYPTION_KEY", encryption_key.decode())
    monkeypatch.setenv("QBO_ENVIRONMENT", "sandbox")
    expires_at = datetime.now(UTC) + timedelta(hours=1)
    token_blob = Fernet(encryption_key).encrypt(
        json.dumps(
            {
                "access_token": "sandbox-access-token",
                "refresh_token": "sandbox-refresh-token",
                "expires_at": expires_at.isoformat(),
                "refresh_token_expires_at": (expires_at + timedelta(days=30)).isoformat(),
                "realm_id": "sandbox-realm-123",
            }
        ).encode()
    )

    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, name) values (%s, %s)",
            (tenant_id, "QBO Sync Test Tenant"),
        )
        conn.execute(
            """
            insert into integrations (tenant_id, provider, oauth_tokens, status)
            values (%s, 'qbo', %s, 'connected')
            """,
            (tenant_id, token_blob),
        )

    state: dict[str, Any] = {
        "customers": [_customer()],
        "invoices": [_invoice()],
    }

    yield {"tenant_id": tenant_id, "state": state}

    with admin_connection() as conn:
        conn.execute("delete from jobs where tenant_id = %s", (tenant_id,))
        conn.execute("delete from invoices where tenant_id = %s", (tenant_id,))
        conn.execute("delete from customers where tenant_id = %s", (tenant_id,))
        conn.execute("delete from integrations where tenant_id = %s", (tenant_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


def _transport_for(state: dict[str, Any]) -> httpx.MockTransport:
    def endpoint(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer sandbox-access-token"
        query = request.url.params["query"]
        state.setdefault("queries", []).append(query)
        if "from Customer" in query:
            if "where Id =" in query:
                requested_id = query.split("where Id = '", 1)[1].split("'", 1)[0]
                rows = [
                    customer
                    for customer in state.get("customer_details", [])
                    if customer["Id"] == requested_id
                ]
                return _response("Customer", rows)
            return _response("Customer", state["customers"])
        if "from Invoice" in query:
            return _response("Invoice", state["invoices"])
        raise AssertionError(f"unexpected QBO query: {query}")

    return httpx.MockTransport(endpoint)


def test_qbo_sync_registration_and_decimal_conversion() -> None:
    from app.connectors.qbo_sync import decimal_to_cents, qbo_sync
    from app.worker import HANDLERS, RECURRING

    assert HANDLERS["qbo_sync"] is qbo_sync
    assert RECURRING["qbo_sync"] == timedelta(minutes=5)
    assert decimal_to_cents(Decimal("74500.00")) == 7_450_000


def test_qbo_sync_is_scheduled_only_for_connected_tenants(
    qbo_sync_fixture: dict[str, Any],
) -> None:
    from app.worker import schedule_tick

    tenant_id = qbo_sync_fixture["tenant_id"]
    with tenant_connection(tenant_id) as conn:
        assert schedule_tick(conn, tenant_id) == 1
        assert schedule_tick(conn, tenant_id) == 0

    with admin_connection() as conn:
        conn.execute(
            "update integrations set status = 'revoked' where tenant_id = %s",
            (tenant_id,),
        )

    with tenant_connection(tenant_id) as conn:
        assert schedule_tick(conn, tenant_id) == 0


def test_qbo_429_uses_worker_queue_retry_backoff(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.queue import enqueue
    from app.worker import process_one

    def rate_limited(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429)

    tenant_id = qbo_sync_fixture["tenant_id"]
    monkeypatch.setattr("app.connectors.qbo._http_transport", httpx.MockTransport(rate_limited))
    with tenant_connection(tenant_id) as conn:
        job_id = enqueue(conn, "qbo_sync", {}, tenant_id)
        assert process_one(conn)
        row = conn.execute(
            "select status, attempts, last_error from jobs where id = %s",
            (job_id,),
        ).fetchone()
    assert row is not None
    assert row[0] == "queued"
    assert row[1] == 1
    assert "rate limited" in row[2]


def test_qbo_sync_inserts_customers_and_invoices_and_is_idempotent(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors import qbo_sync

    state = qbo_sync_fixture["state"]
    monkeypatch.setattr("app.connectors.qbo._http_transport", _transport_for(state))
    tenant_id = qbo_sync_fixture["tenant_id"]

    with tenant_connection(tenant_id) as conn:
        qbo_sync.qbo_sync(conn, _job(tenant_id))

    with admin_connection() as conn:
        first = conn.execute(
            """
            select c.qbo_id, c.name, c.terms, i.qbo_id, i.number,
                   i.amount_cents, i.balance_cents, i.issued_date,
                   i.due_date, i.po_reference, i.status, c.synced_at, i.synced_at
            from customers c join invoices i on i.customer_id = c.id
            where c.tenant_id = %s
            """,
            (tenant_id,),
        ).fetchone()
    assert first is not None
    assert first[:11] == (
        "customer-1",
        "Acme Manufacturing",
        "Net 30",
        "invoice-1",
        "INV-1001",
        7_450_000,
        7_450_000,
        date(2026, 8, 1),
        date(2026, 8, 31),
        "PO-7788",
        "Overdue",
    )
    customer_synced_at, invoice_synced_at = first[11:]

    with tenant_connection(tenant_id) as conn:
        qbo_sync.qbo_sync(conn, _job(tenant_id))

    with admin_connection() as conn:
        second = conn.execute(
            """
            select c.qbo_id, c.name, c.terms, i.qbo_id, i.number,
                   i.amount_cents, i.balance_cents, i.issued_date,
                   i.due_date, i.po_reference, i.status, c.synced_at, i.synced_at
            from customers c join invoices i on i.customer_id = c.id
            where c.tenant_id = %s
            """,
            (tenant_id,),
        ).fetchone()
    assert second == first
    assert customer_synced_at == second[11]
    assert invoice_synced_at == second[12]
    assert any("MetaData.LastUpdatedTime >" in query for query in state["queries"])


def test_qbo_sync_updates_changed_balance_with_exact_cents(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors import qbo_sync

    state = qbo_sync_fixture["state"]
    monkeypatch.setattr("app.connectors.qbo._http_transport", _transport_for(state))
    tenant_id = qbo_sync_fixture["tenant_id"]

    with tenant_connection(tenant_id) as conn:
        qbo_sync.qbo_sync(conn, _job(tenant_id))
    state["invoices"][0]["Balance"] = "70000.01"

    with tenant_connection(tenant_id) as conn:
        qbo_sync.qbo_sync(conn, _job(tenant_id))

    with admin_connection() as conn:
        row = conn.execute(
            "select amount_cents, balance_cents from invoices where tenant_id = %s",
            (tenant_id,),
        ).fetchone()
    assert row == (7_450_000, 7_000_001)


def test_qbo_sync_maps_absent_po_number_to_null(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors import qbo_sync

    state = qbo_sync_fixture["state"]
    state["invoices"][0].pop("PONumber")
    monkeypatch.setattr("app.connectors.qbo._http_transport", _transport_for(state))
    tenant_id = qbo_sync_fixture["tenant_id"]

    with tenant_connection(tenant_id) as conn:
        qbo_sync.qbo_sync(conn, _job(tenant_id))

    with admin_connection() as conn:
        row = conn.execute(
            "select po_reference, status from invoices where tenant_id = %s",
            (tenant_id,),
        ).fetchone()
    assert row == (None, "Overdue")


def test_qbo_sync_fetches_and_creates_unseen_invoice_customer_first(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors import qbo_sync

    state = qbo_sync_fixture["state"]
    state["customers"] = []
    state["invoices"] = [_invoice(customer_id="customer-2")]
    state["customer_details"] = [_customer("customer-2", "New Customer")]
    monkeypatch.setattr("app.connectors.qbo._http_transport", _transport_for(state))
    tenant_id = qbo_sync_fixture["tenant_id"]

    with tenant_connection(tenant_id) as conn:
        qbo_sync.qbo_sync(conn, _job(tenant_id))

    with admin_connection() as conn:
        row = conn.execute(
            """
            select c.qbo_id, c.name, i.qbo_id, i.customer_id = c.id
            from customers c join invoices i on i.customer_id = c.id
            where c.tenant_id = %s
            """,
            (tenant_id,),
        ).fetchone()
    assert row == ("customer-2", "New Customer", "invoice-1", True)


def test_qbo_sync_requests_json_not_xml(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """QBO's /query endpoint answers in XML unless JSON is explicitly asked for.

    Without this header the live sandbox returns an XML document and the sync
    dies in json.loads; the mock transport happily returns JSON either way, so
    only an explicit assertion catches it.
    """
    from app.connectors.qbo_sync import qbo_sync

    seen: list[str | None] = []
    state = qbo_sync_fixture["state"]
    inner = _transport_for(state)

    def capture(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("Accept"))
        return inner.handler(request)  # type: ignore[attr-defined,no-any-return]

    tenant_id = qbo_sync_fixture["tenant_id"]
    monkeypatch.setattr("app.connectors.qbo._http_transport", httpx.MockTransport(capture))
    with tenant_connection(tenant_id) as conn:
        qbo_sync(conn, _job(tenant_id))

    assert seen, "expected at least one QBO query request"
    assert all(accept == "application/json" for accept in seen), seen
