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


def _customer(
    qbo_id: str = "customer-1",
    name: str = "Acme Manufacturing",
    email: str | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "Id": qbo_id,
        "DisplayName": name,
        "SalesTermRef": {"value": "Net 30"},
        "MetaData": {"LastUpdatedTime": "2026-08-31T10:00:00-07:00"},
    }
    if email is not None:
        row["PrimaryEmailAddr"] = {"Address": email}
    return row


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
        "CustomField": [
            {"DefinitionId": "1", "Type": "StringType", "StringValue": "PO-7788"}
        ],
        "Status": "Overdue",
        "MetaData": {"LastUpdatedTime": "2026-08-31T10:00:00-07:00"},
    }


def _payment(
    qbo_id: str = "payment-1",
    customer_id: str = "customer-1",
    amount: str = "45000.00",
    linked_invoice: str | None = "invoice-1",
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "Id": qbo_id,
        "CustomerRef": {"value": customer_id},
        "TotalAmt": amount,
        "TxnDate": "2026-08-15",
        "MetaData": {"LastUpdatedTime": "2026-08-31T10:00:00-07:00"},
    }
    if linked_invoice is not None:
        row["Line"] = [
            {"Amount": amount, "LinkedTxn": [{"TxnId": linked_invoice, "TxnType": "Invoice"}]}
        ]
    return row


def _credit_memo(
    qbo_id: str = "credit-1",
    customer_id: str = "customer-1",
    amount: str = "1250.50",
) -> dict[str, Any]:
    return {
        "Id": qbo_id,
        "CustomerRef": {"value": customer_id},
        "TotalAmt": amount,
        "TxnDate": "2026-08-20",
        "PrivateNote": "Goodwill credit",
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
        "payments": [_payment()],
        "credit_notes": [_credit_memo()],
    }

    yield {"tenant_id": tenant_id, "state": state}

    with admin_connection() as conn:
        # A sync audits itself (`qbo_synced`, #36); the row references the tenant.
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        conn.execute("delete from jobs where tenant_id = %s", (tenant_id,))
        conn.execute("delete from payments where tenant_id = %s", (tenant_id,))
        conn.execute("delete from credit_notes where tenant_id = %s", (tenant_id,))
        conn.execute("delete from invoices where tenant_id = %s", (tenant_id,))
        conn.execute("delete from contacts where tenant_id = %s", (tenant_id,))
        conn.execute("delete from customers where tenant_id = %s", (tenant_id,))
        conn.execute("delete from integrations where tenant_id = %s", (tenant_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


def _transport_for(state: dict[str, Any]) -> httpx.MockTransport:
    def endpoint(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer sandbox-access-token"
        query = request.url.params["query"]
        state.setdefault("queries", []).append(query)
        if "from Customer" in query:
            # QBO hides deactivated customers from every Customer query -- a
            # lookup by Id included -- unless the query asks for both states.
            # Modelling that is the whole point: a mock that always returns the
            # row cannot catch a sync that never asked for inactive ones.
            include_inactive = "Active in (true, false)" in query
            if "where Id =" in query:
                requested_id = query.split("where Id = '", 1)[1].split("'", 1)[0]
                rows = [
                    customer
                    for customer in state.get("customer_details", [])
                    if customer["Id"] == requested_id
                    and (include_inactive or customer.get("Active", True))
                ]
                return _response("Customer", rows)
            return _response(
                "Customer",
                [
                    customer
                    for customer in state["customers"]
                    if include_inactive or customer.get("Active", True)
                ],
            )
        if "from Invoice" in query:
            return _response("Invoice", state["invoices"])
        if "from Payment" in query:
            if state.get("payment_error"):
                raise httpx.ConnectError("QBO payments unreachable")
            return _response("Payment", state.get("payments", []))
        if "from CreditMemo" in query:
            return _response("CreditMemo", state.get("credit_notes", []))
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
    from app.worker import RECURRING, schedule_tick

    tenant_id = qbo_sync_fixture["tenant_id"]
    with tenant_connection(tenant_id) as conn:
        # One job per recurring kind (qbo_sync + open_cases since #17), never a duplicate.
        assert schedule_tick(conn, tenant_id) == len(RECURRING)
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


def test_qbo_429_surfaces_intuit_detail_and_retry_after(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A throttled sandbox should read as "sandbox throttle", not a mystery.

    Intuit's fault detail and Retry-After (when sent) fold into last_error so
    a human seeing a real 429 in sync_health knows immediately what happened,
    instead of the bare "QBO API rate limited the sync".
    """

    from app.queue import enqueue
    from app.worker import process_one

    def rate_limited(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"Retry-After": "60"},
            json={
                "fault": {
                    "error": [
                        {
                            "message": "message=ThrottleExceeded; errorCode=003001; statusCode=429",
                            "detail": "The request limit was reached. Try again later",
                        }
                    ]
                }
            },
        )

    tenant_id = qbo_sync_fixture["tenant_id"]
    monkeypatch.setattr("app.connectors.qbo._http_transport", httpx.MockTransport(rate_limited))
    with tenant_connection(tenant_id) as conn:
        job_id = enqueue(conn, "qbo_sync", {}, tenant_id)
        assert process_one(conn)
        row = conn.execute(
            "select last_error from jobs where id = %s",
            (job_id,),
        ).fetchone()
    assert row is not None
    assert "ThrottleExceeded" in row[0]
    assert "retry after 60s" in row[0]


def test_qbo_429_without_fault_body_or_retry_after_stays_generic(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bare 429 (no body, no header) must not raise on missing fields."""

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
            "select last_error from jobs where id = %s",
            (job_id,),
        ).fetchone()
    assert row is not None
    assert row[0] == "QBO API rate limited the sync"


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


def test_qbo_sync_overlap_recovers_row_hidden_on_first_delta_run(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A briefly invisible QBO row must be found after the cursor advances."""
    from app.connectors import qbo_sync as qbo_sync_module

    tenant_id = qbo_sync_fixture["tenant_id"]
    customer = _customer()
    invoice = _invoice()
    for row in (customer, invoice):
        row["MetaData"] = {"LastUpdatedTime": "2026-08-31T09:59:00Z"}
    queries: list[str] = []
    run_number = 0

    def endpoint(request: httpx.Request) -> httpx.Response:
        nonlocal run_number
        query = request.url.params["query"]
        queries.append(query)
        entity = query.split("from ", 1)[1].split()[0]
        if entity == "Customer":
            run_number += 1
        # QBO's first successful read misses records written just before it;
        # subsequent reads expose them according to the requested timestamp.
        if run_number == 1:
            return _response(entity, [])
        rows_by_entity = {
            "Customer": [customer],
            "Invoice": [invoice],
            "Payment": [],
            "CreditMemo": [],
        }
        rows = rows_by_entity[entity]
        marker = "MetaData.LastUpdatedTime > '"
        if marker in query:
            threshold = datetime.strptime(
                query.split(marker, 1)[1].split("'", 1)[0], "%Y-%m-%dT%H:%M:%SZ"
            ).replace(tzinfo=UTC)
            rows = [
                row
                for row in rows
                if datetime.fromisoformat(
                    str(row["MetaData"]["LastUpdatedTime"])
                ).astimezone(UTC)
                > threshold
            ]
        return _response(entity, rows)

    class ClockDateTimeMeta(type):
        def __instancecheck__(self, instance: object) -> bool:
            return isinstance(instance, datetime)

    class ClockDateTime(datetime, metaclass=ClockDateTimeMeta):
        current = datetime(2026, 8, 31, 10, 0, tzinfo=UTC)

        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return cls.current if tz is None else cls.current.astimezone(tz)

    monkeypatch.setattr("app.connectors.qbo._http_transport", httpx.MockTransport(endpoint))
    monkeypatch.setattr(qbo_sync_module, "datetime", ClockDateTime)

    with tenant_connection(tenant_id) as conn:
        qbo_sync_module.qbo_sync(conn, _job(tenant_id))

    with admin_connection() as conn:
        cursor = conn.execute(
            "select last_sync_at from integrations where tenant_id = %s", (tenant_id,)
        ).fetchone()
    assert cursor == (ClockDateTime.current,)

    ClockDateTime.current = datetime(2026, 8, 31, 10, 10, tzinfo=UTC)
    with tenant_connection(tenant_id) as conn:
        qbo_sync_module.qbo_sync(conn, _job(tenant_id))

    with admin_connection() as conn:
        recovered = conn.execute(
            "select qbo_id from invoices where tenant_id = %s", (tenant_id,)
        ).fetchall()
    assert recovered == [("invoice-1",)]
    assert "2026-08-31T09:55:00Z" in queries[4]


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
    state["invoices"][0].pop("CustomField")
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


def test_qbo_sync_ignores_non_legacy_custom_field(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A custom field outside the 3 legacy slots (DefinitionId 1-3) never
    reaches the Accounting API on a real company, but stay defensive: it
    must not be misread as a PO reference if it ever showed up."""
    from app.connectors import qbo_sync

    state = qbo_sync_fixture["state"]
    state["invoices"][0]["CustomField"] = [
        {"DefinitionId": "7", "Name": "Project Code", "Type": "StringType", "StringValue": "PRJ-1"}
    ]
    monkeypatch.setattr("app.connectors.qbo._http_transport", _transport_for(state))
    tenant_id = qbo_sync_fixture["tenant_id"]

    with tenant_connection(tenant_id) as conn:
        qbo_sync.qbo_sync(conn, _job(tenant_id))

    with admin_connection() as conn:
        row = conn.execute(
            "select po_reference from invoices where tenant_id = %s",
            (tenant_id,),
        ).fetchone()
    assert row == (None,)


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


def test_qbo_sync_backfills_a_deactivated_invoice_customer(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deactivated customer's invoices are still real receivables.

    Deactivating an old customer is routine in QuickBooks, and it removes them
    from every Customer query -- including the by-Id backfill below -- unless
    the query opts into both states. Their invoices keep syncing regardless, so
    a sync that cannot resolve them fails the whole run for the tenant.
    """

    from app.connectors import qbo_sync

    state = qbo_sync_fixture["state"]
    state["customers"] = []
    state["invoices"] = [_invoice(customer_id="customer-2")]
    retired = _customer("customer-2", "Retired Customer")
    retired["Active"] = False
    state["customer_details"] = [retired]
    monkeypatch.setattr("app.connectors.qbo._http_transport", _transport_for(state))
    tenant_id = qbo_sync_fixture["tenant_id"]

    with tenant_connection(tenant_id) as conn:
        qbo_sync.qbo_sync(conn, _job(tenant_id))

    with admin_connection() as conn:
        row = conn.execute(
            """
            select c.qbo_id, c.name, i.qbo_id
            from customers c join invoices i on i.customer_id = c.id
            where c.tenant_id = %s
            """,
            (tenant_id,),
        ).fetchone()
    assert row == ("customer-2", "Retired Customer", "invoice-1")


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


def test_qbo_sync_upserts_payments_and_credit_notes_idempotently(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.qbo_sync import qbo_sync

    tenant_id = qbo_sync_fixture["tenant_id"]
    state = qbo_sync_fixture["state"]
    monkeypatch.setattr("app.connectors.qbo._http_transport", _transport_for(state))

    with tenant_connection(tenant_id) as conn:
        qbo_sync(conn, _job(tenant_id))
        payment = conn.execute(
            "select qbo_id, amount_cents, received_date, matched_invoice_id, matched_by, payload"
            " from payments where tenant_id = %s",
            (tenant_id,),
        ).fetchall()
        credit = conn.execute(
            "select qbo_id, amount_cents, reason, issued_date from credit_notes"
            " where tenant_id = %s",
            (tenant_id,),
        ).fetchall()

    assert len(payment) == 1
    assert payment[0][0] == "payment-1"
    assert payment[0][1] == 4_500_000  # exact cents, never a float
    assert payment[0][2] == date(2026, 8, 15)
    # Matching is #31's job — the sync mirrors the linkage and matches nothing.
    assert payment[0][3] is None
    assert payment[0][4] is None
    assert payment[0][5]["LinkedTxn"] == [{"TxnId": "invoice-1", "TxnType": "Invoice"}]

    assert len(credit) == 1
    assert credit[0][0] == "credit-1"
    assert credit[0][1] == 125_050
    assert credit[0][2] == "Goodwill credit"
    assert credit[0][3] == date(2026, 8, 20)

    # Identical rerun must not duplicate.
    with tenant_connection(tenant_id) as conn:
        qbo_sync(conn, _job(tenant_id))
        counts = conn.execute(
            "select (select count(*) from payments where tenant_id = %s),"
            "       (select count(*) from credit_notes where tenant_id = %s)",
            (tenant_id, tenant_id),
        ).fetchone()
    assert counts == (1, 1)


def test_qbo_sync_writes_sync_health_counts(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.qbo_sync import qbo_sync

    tenant_id = qbo_sync_fixture["tenant_id"]
    state = qbo_sync_fixture["state"]
    monkeypatch.setattr("app.connectors.qbo._http_transport", _transport_for(state))

    with tenant_connection(tenant_id) as conn:
        qbo_sync(conn, _job(tenant_id))
        health = conn.execute(
            "select sync_health from integrations where tenant_id = %s", (tenant_id,)
        ).fetchone()

    assert health is not None
    counts = health[0]["counts"]
    assert counts == {"customers": 1, "invoices": 1, "payments": 1, "credit_notes": 1}
    assert health[0]["last_error"] is None
    assert health[0]["last_success_at"] is not None
    assert health[0]["last_run_at"] is not None


def test_qbo_sync_records_fetch_error_in_sync_health_without_killing_worker(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failing fetch must surface verbatim in sync_health and stay a queue failure."""
    from app.queue import enqueue
    from app.worker import process_one

    tenant_id = qbo_sync_fixture["tenant_id"]
    state = qbo_sync_fixture["state"]
    state["payment_error"] = True
    monkeypatch.setattr("app.connectors.qbo._http_transport", _transport_for(state))

    with tenant_connection(tenant_id) as conn:
        enqueue(conn, "qbo_sync", {}, tenant_id)
        # The worker survives: process_one returns True and does not raise.
        assert process_one(conn) is True
        health = conn.execute(
            "select sync_health, last_sync_at from integrations where tenant_id = %s",
            (tenant_id,),
        ).fetchone()

    assert health is not None
    assert health[0]["last_error"], "sync_health.last_error must carry the failure"
    assert "QBO API request failed" in health[0]["last_error"]
    # A failed run must not advance last_sync_at, or the next delta skips rows.
    assert health[1] is None


def test_qbo_sync_writes_billing_contact_from_primary_email(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A customer with PrimaryEmailAddr produces a billing contacts row (#113)."""
    from app.connectors.qbo_sync import qbo_sync

    tenant_id = qbo_sync_fixture["tenant_id"]
    state = qbo_sync_fixture["state"]
    state["customers"] = [_customer(email="ap@acme.example")]
    monkeypatch.setattr("app.connectors.qbo._http_transport", _transport_for(state))

    with tenant_connection(tenant_id) as conn:
        qbo_sync(conn, _job(tenant_id))

    with admin_connection() as conn:
        rows = conn.execute(
            """
            select ct.email, ct.name, ct.is_billing, ct.bounced_at
            from contacts ct
            join customers c on c.id = ct.customer_id
            where ct.tenant_id = %s and c.qbo_id = %s
            """,
            (tenant_id, "customer-1"),
        ).fetchall()

    assert rows == [("ap@acme.example", "Acme Manufacturing", True, None)]


def test_qbo_sync_writes_no_contact_when_primary_email_absent(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """QBO sandbox data commonly omits PrimaryEmailAddr; sync must not invent one."""
    from app.connectors.qbo_sync import qbo_sync

    tenant_id = qbo_sync_fixture["tenant_id"]
    state = qbo_sync_fixture["state"]
    state["customers"] = [_customer(email=None)]
    monkeypatch.setattr("app.connectors.qbo._http_transport", _transport_for(state))

    with tenant_connection(tenant_id) as conn:
        qbo_sync(conn, _job(tenant_id))

    with admin_connection() as conn:
        rows = conn.execute(
            "select count(*) from contacts where tenant_id = %s", (tenant_id,)
        ).fetchone()

    assert rows == (0,)


def test_qbo_sync_billing_contact_is_idempotent_and_preserves_bounce(
    qbo_sync_fixture: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A resync must not duplicate the contact row nor clear a real bounce flag."""
    from app.connectors.qbo_sync import qbo_sync

    tenant_id = qbo_sync_fixture["tenant_id"]
    state = qbo_sync_fixture["state"]
    state["customers"] = [_customer(email="ap@acme.example")]
    monkeypatch.setattr("app.connectors.qbo._http_transport", _transport_for(state))

    with tenant_connection(tenant_id) as conn:
        qbo_sync(conn, _job(tenant_id))

    # gmail_bounce.py (#53) owns bounced_at; simulate a real bounce being recorded.
    with admin_connection() as conn:
        conn.execute(
            "update contacts set bounced_at = now() where tenant_id = %s", (tenant_id,)
        )
        bounced_at = conn.execute(
            "select bounced_at from contacts where tenant_id = %s", (tenant_id,)
        ).fetchone()
    assert bounced_at is not None and bounced_at[0] is not None

    # A resync with the same email must not duplicate the row or clear the bounce.
    state["customers"] = [_customer(name="Acme Mfg Renamed", email="ap@acme.example")]
    with tenant_connection(tenant_id) as conn:
        qbo_sync(conn, _job(tenant_id))

    with admin_connection() as conn:
        rows = conn.execute(
            "select email, name, is_billing, bounced_at from contacts where tenant_id = %s",
            (tenant_id,),
        ).fetchall()

    assert len(rows) == 1
    assert rows[0][0] == "ap@acme.example"
    assert rows[0][1] == "Acme Mfg Renamed"
    assert rows[0][2] is True
    assert rows[0][3] is not None
