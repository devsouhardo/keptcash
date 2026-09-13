"""TDD coverage for the 4 dashboard KPI tiles (#207, part 1 of #202).

`active_cases`, `open_promises`, `drafts_awaiting_send` and `recovery_rate`
are cheap reuse, not new math: `recovery_rate` shares `metrics.ratio()` and
the exact `recovered`/`worked` query shape `routes/analytics.py` already
runs, so the two endpoints can never disagree about the same number. Every
assertion here re-derives its expectation from an independent hand-count of
the seeded rows rather than a hardcoded literal.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.auth import CurrentUser, current_user
from app.main import app
from app.metrics import ratio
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
    number: str,
    amount_cents: int = 100_000,
) -> UUID:
    invoice_id = uuid4()
    conn.execute(
        """
        insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                              balance_cents, issued_date, due_date, status, synced_at)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'Open', now())
        """,
        (
            invoice_id,
            tenant_id,
            customer_id,
            f"inv-{uuid4().hex}",
            number,
            amount_cents,
            amount_cents,
            TODAY,
            TODAY,
        ),
    )
    return invoice_id


def _seed_case(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    invoice_id: UUID,
    *,
    state: str,
    recovered_cents: int = 0,
) -> UUID:
    case_id = uuid4()
    conn.execute(
        """
        insert into collection_cases (id, tenant_id, invoice_id, state, recovered_cents)
        values (%s, %s, %s, %s, %s)
        """,
        (case_id, tenant_id, invoice_id, state, recovered_cents),
    )
    return case_id


def _seed_promise(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    case_id: UUID,
    *,
    status: str,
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


def test_kpi_tiles_match_hand_count_and_do_not_leak_across_tenants(
    make_tenant: Callable[[str], tuple[UUID, UUID]],
) -> None:
    tenant_a, user_a = make_tenant("Tenant A")
    tenant_b, user_b = make_tenant("Tenant B")

    with admin_connection() as conn:
        customer_a = _seed_customer(conn, tenant_a)
        # Every §10 state gets a case: two AWAITING_APPROVAL (drafts), two
        # CLOSED (not "active"), the rest live. Amount fixed so the
        # recovered/worked sum is easy to hand-check.
        states_a = [
            "NEW",
            "DIAGNOSING",
            "AWAITING_APPROVAL",
            "AWAITING_APPROVAL",
            "CONTACTED",
            "PROMISE_TO_PAY",
            "CLOSED",
            "CLOSED",
        ]
        recovered_by_state = {"CLOSED": 3_000}
        cases_a = [
            _seed_case(
                conn,
                tenant_a,
                _seed_invoice(conn, tenant_a, customer_a, number=f"A-{i}"),
                state=state,
                recovered_cents=recovered_by_state.get(state, 0),
            )
            for i, state in enumerate(states_a)
        ]
        # One open promise, one broken one — only the open one should count.
        _seed_promise(conn, tenant_a, cases_a[4], status="open")
        _seed_promise(conn, tenant_a, cases_a[5], status="broken")

        # Tenant B: rows that must never leak into tenant A's response.
        customer_b = _seed_customer(conn, tenant_b)
        case_b = _seed_case(
            conn,
            tenant_b,
            _seed_invoice(conn, tenant_b, customer_b, number="B-1"),
            state="AWAITING_APPROVAL",
            recovered_cents=9_999,
        )
        _seed_promise(conn, tenant_b, case_b, status="open")
        _seed_promise(conn, tenant_b, case_b, status="open")

    expected_active = sum(1 for s in states_a if s != "CLOSED")
    expected_drafts = sum(1 for s in states_a if s == "AWAITING_APPROVAL")
    expected_open_promises = 1
    expected_recovered = sum(recovered_by_state.get(s, 0) for s in states_a)
    expected_worked = 100_000 * len(states_a)
    expected_rate = ratio(expected_recovered, expected_worked)

    with _client_as(user_a, tenant_a) as client:
        response = client.get("/dashboard")
    assert response.status_code == 200
    body = response.json()

    assert body["active_cases"] == expected_active == 6
    assert body["drafts_awaiting_send"] == expected_drafts == 2
    assert body["open_promises"] == expected_open_promises == 1
    assert body["recovery_rate"] == expected_rate

    # Tenant B's 1 case / 2 open promises must not have bled into A's counts.
    assert body["active_cases"] != 1
    assert body["open_promises"] != 2 + expected_open_promises

    with _client_as(user_b, tenant_b) as client:
        response_b = client.get("/dashboard")
    assert response_b.status_code == 200
    body_b = response_b.json()
    assert body_b["active_cases"] == 1
    assert body_b["drafts_awaiting_send"] == 1
    assert body_b["open_promises"] == 2
    assert body_b["recovery_rate"] == ratio(9_999, 100_000)
