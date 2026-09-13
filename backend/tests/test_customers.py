"""TDD coverage for the customer detail API (issue #210, part 4 of #202).

Outstanding/overdue math is asserted against `app.metrics`'s own functions
rather than hardcoded literals — golden rule: exactly one definition of that
arithmetic in the codebase. Database-backed (RLS + tenant isolation are the
point), so the whole module carries a skip guard for CI's DB-less backend job.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.auth import CurrentUser, current_user
from app.main import app
from app.metrics import InvoiceRow, overdue_cents, total_ar_cents
from app.migrate import run
from app.tenancy import admin_connection

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")
TODAY = datetime.now(UTC).date()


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


def _due(days_past_due: int) -> date:
    return date.fromordinal(TODAY.toordinal() - days_past_due)


def _seed_tenant(conn: psycopg.Connection[Any], name: str) -> tuple[UUID, UUID]:
    tenant_id, role_id, user_id = uuid4(), uuid4(), uuid4()
    conn.execute(
        "insert into tenants (id, clerk_org_id, name) values (%s, %s, %s)",
        (tenant_id, f"org_{uuid4().hex}", name),
    )
    conn.execute(
        """
        insert into roles (id, tenant_id, clerk_role, name, rank)
        values (%s, %s, 'org:staff', 'staff', 10)
        """,
        (role_id, tenant_id),
    )
    conn.execute(
        """
        insert into users (id, tenant_id, clerk_user_id, email, role_id)
        values (%s, %s, %s, %s, %s)
        """,
        (user_id, tenant_id, f"user_{uuid4().hex}", f"{uuid4().hex}@dev.local", role_id),
    )
    return tenant_id, user_id


def _seed_customer(conn: psycopg.Connection[Any], tenant_id: UUID, name: str = "Acme Co") -> UUID:
    customer_id = uuid4()
    conn.execute(
        """
        insert into customers (id, tenant_id, qbo_id, name, synced_at)
        values (%s, %s, %s, %s, now())
        """,
        (customer_id, tenant_id, f"cust-{uuid4().hex}", name),
    )
    return customer_id


def _seed_invoice(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    customer_id: UUID,
    *,
    number: str = "INV-1",
    amount_cents: int = 10_000,
    balance_cents: int = 10_000,
    days_past_due: int = 10,
    status: str = "Open",
) -> UUID:
    invoice_id = uuid4()
    conn.execute(
        """
        insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                              balance_cents, issued_date, due_date, status, synced_at)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
        """,
        (
            invoice_id,
            tenant_id,
            customer_id,
            f"inv-{uuid4().hex}",
            number,
            amount_cents,
            balance_cents,
            _due(days_past_due + 30),
            _due(days_past_due),
            status,
        ),
    )
    return invoice_id


def _seed_case(conn: psycopg.Connection[Any], tenant_id: UUID, invoice_id: UUID) -> UUID:
    case_id = uuid4()
    conn.execute(
        "insert into collection_cases (id, tenant_id, invoice_id) values (%s, %s, %s)",
        (case_id, tenant_id, invoice_id),
    )
    return case_id


def _seed_promise(
    conn: psycopg.Connection[Any], tenant_id: UUID, case_id: UUID, *, status: str
) -> UUID:
    communication_id = uuid4()
    conn.execute(
        """
        insert into communications (id, tenant_id, case_id, direction, sent_body)
        values (%s, %s, %s, 'inbound', 'promise reply')
        """,
        (communication_id, tenant_id, case_id),
    )
    promise_id = uuid4()
    conn.execute(
        """
        insert into promises_to_pay
          (id, tenant_id, case_id, amount_cents, promised_date, source_communication_id, status)
        values (%s, %s, %s, %s, %s, %s, %s)
        """,
        (promise_id, tenant_id, case_id, 5_000, TODAY, communication_id, status),
    )
    return promise_id


@pytest.fixture
def make_tenant() -> Iterator[Callable[[str], tuple[UUID, UUID]]]:
    """Yield a factory creating a tenant+staff user, cleaning up everything after."""

    run(DATABASE_URL)
    created: list[UUID] = []

    def _make(name: str = "Test Tenant") -> tuple[UUID, UUID]:
        with admin_connection() as conn:
            tenant_id, user_id = _seed_tenant(conn, name)
        created.append(tenant_id)
        return tenant_id, user_id

    yield _make

    with admin_connection() as conn:
        for tenant_id in created:
            conn.execute("delete from promises_to_pay where tenant_id = %s", (tenant_id,))
            conn.execute("delete from communications where tenant_id = %s", (tenant_id,))
            conn.execute("delete from collection_cases where tenant_id = %s", (tenant_id,))
            conn.execute("delete from invoices where tenant_id = %s", (tenant_id,))
            conn.execute("delete from customers where tenant_id = %s", (tenant_id,))
            conn.execute("delete from users where tenant_id = %s", (tenant_id,))
            conn.execute("delete from roles where tenant_id = %s", (tenant_id,))
            conn.execute("delete from tenants where id = %s", (tenant_id,))


@contextmanager
def _client_as(user_id: UUID, tenant_id: UUID) -> Iterator[TestClient]:
    app.dependency_overrides[current_user] = lambda: CurrentUser(
        id=user_id,
        tenant_id=tenant_id,
        clerk_user_id="user_test",
        email="test@dev.local",
        clerk_role="org:staff",
    )
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(current_user, None)


def test_customer_detail_returns_exact_expected_shape(
    make_tenant: Callable[[str], tuple[UUID, UUID]],
) -> None:
    tenant_id, user_id = make_tenant()
    with admin_connection() as conn:
        customer_id = _seed_customer(conn, tenant_id, name="Widgets Inc")

        open_invoice_id = _seed_invoice(
            conn,
            tenant_id,
            customer_id,
            number="INV-OPEN",
            amount_cents=10_000,
            balance_cents=10_000,
            days_past_due=10,
            status="Open",
        )
        settled_invoice_id = _seed_invoice(
            conn,
            tenant_id,
            customer_id,
            number="INV-SETTLED",
            amount_cents=5_000,
            balance_cents=0,
            days_past_due=5,
            status="Paid",
        )

        kept_case_id = _seed_case(conn, tenant_id, open_invoice_id)
        broken_case_id = _seed_case(conn, tenant_id, settled_invoice_id)
        _seed_promise(conn, tenant_id, kept_case_id, status="kept")
        _seed_promise(conn, tenant_id, broken_case_id, status="broken")

    expected_invoices = [
        InvoiceRow(
            amount_cents=10_000, balance_cents=10_000, issued_date=_due(40), due_date=_due(10)
        ),
        InvoiceRow(
            amount_cents=5_000, balance_cents=0, issued_date=_due(35), due_date=_due(5)
        ),
    ]
    expected_total_outstanding = total_ar_cents(expected_invoices)
    expected_overdue = overdue_cents(expected_invoices, TODAY)

    with _client_as(user_id, tenant_id) as client:
        response = client.get(f"/customers/{customer_id}")
    assert response.status_code == 200
    body = response.json()

    assert body["id"] == str(customer_id)
    assert body["name"] == "Widgets Inc"
    assert body["total_outstanding_cents"] == expected_total_outstanding == 10_000
    assert body["overdue_cents"] == expected_overdue == 10_000
    assert body["promises"] == {"kept": 1, "broken": 1}

    open_invoices = body["open_invoices"]
    assert [item["id"] for item in open_invoices] == [str(open_invoice_id)]
    assert open_invoices[0]["number"] == "INV-OPEN"
    assert open_invoices[0]["amount_cents"] == 10_000
    assert open_invoices[0]["balance_cents"] == 10_000
    assert open_invoices[0]["status"] == "Open"


def test_cross_tenant_customer_id_returns_404_not_403(
    make_tenant: Callable[[str], tuple[UUID, UUID]],
) -> None:
    tenant_a, user_a = make_tenant("Tenant A")
    tenant_b, user_b = make_tenant("Tenant B")
    with admin_connection() as conn:
        customer_b = _seed_customer(conn, tenant_b)

    with _client_as(user_a, tenant_a) as client:
        response = client.get(f"/customers/{customer_b}")
    assert response.status_code == 404

    with _client_as(user_b, tenant_b) as client:
        response = client.get(f"/customers/{customer_b}")
    assert response.status_code == 200


def test_unknown_customer_id_returns_404(
    make_tenant: Callable[[str], tuple[UUID, UUID]],
) -> None:
    tenant_id, user_id = make_tenant()
    with _client_as(user_id, tenant_id) as client:
        response = client.get(f"/customers/{uuid4()}")
    assert response.status_code == 404
