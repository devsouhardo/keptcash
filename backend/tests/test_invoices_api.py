"""TDD coverage for the invoices list + detail API (issue #13).

Every aging-bucket assertion here re-derives its expectation from
`app.metrics`'s own boundary functions rather than hardcoding day-count
literals — golden rule: exactly one definition of a bucket boundary in the
codebase. These tests are database-backed (RLS + tenant isolation are the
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
from app.metrics import InvoiceRow, bucket_label, days_overdue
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


def _seed_case(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    invoice_id: UUID,
    *,
    state: str = "NEW",
    blocker_type: str | None = None,
) -> UUID:
    case_id = uuid4()
    conn.execute(
        """
        insert into collection_cases (id, tenant_id, invoice_id, state, blocker_type)
        values (%s, %s, %s, %s, %s)
        """,
        (case_id, tenant_id, invoice_id, state, blocker_type),
    )
    return case_id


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


def test_bucket_filter_matches_metrics_boundary_math(
    make_tenant: Callable[[str], tuple[UUID, UUID]],
) -> None:
    tenant_id, user_id = make_tenant()
    with admin_connection() as conn:
        customer_id = _seed_customer(conn, tenant_id)

        # One invoice pinned at every boundary metrics.py defines, plus a
        # not-yet-due invoice and a paid-off (balance 0) overdue invoice —
        # both of which must fall in NO bucket.
        boundary_days = [-5, 1, 30, 31, 60, 61, 90, 91]
        expected_bucket_by_days = {
            days: bucket_label(days_overdue(InvoiceRow(0, 100, TODAY, _due(days)), TODAY))
            for days in boundary_days
        }
        invoice_ids_by_days = {
            days: _seed_invoice(conn, tenant_id, customer_id, days_past_due=days)
            for days in boundary_days
        }
        paid_off_id = _seed_invoice(
            conn, tenant_id, customer_id, days_past_due=45, balance_cents=0
        )
        _seed_case(
            conn, tenant_id, invoice_ids_by_days[31], state="DIAGNOSING", blocker_type="missing_po"
        )

    with _client_as(user_id, tenant_id) as client:
        for label in ("0-30", "31-60", "61-90", "90+"):
            response = client.get("/invoices", params={"bucket": label})
            assert response.status_code == 200
            body = response.json()
            returned_ids = {item["id"] for item in body["items"]}
            expected_ids = {
                str(invoice_ids_by_days[days])
                for days in boundary_days
                if expected_bucket_by_days[days] == label
            }
            assert returned_ids == expected_ids, label
            assert str(paid_off_id) not in returned_ids

        # Unfiltered: every invoice appears, current/paid ones carry a null bucket.
        response = client.get("/invoices")
        body = response.json()
        by_id = {item["id"]: item for item in body["items"]}
        assert by_id[str(invoice_ids_by_days[-5])]["bucket"] is None
        assert by_id[str(paid_off_id)]["bucket"] is None
        assert by_id[str(invoice_ids_by_days[31])]["bucket"] == "31-60"
        assert by_id[str(invoice_ids_by_days[91])]["bucket"] == "90+"
        # The invoice's case (one per invoice) rides along; no case -> nulls.
        assert by_id[str(invoice_ids_by_days[31])]["blocker"] == "missing_po"
        assert by_id[str(invoice_ids_by_days[31])]["case_state"] == "DIAGNOSING"
        assert by_id[str(invoice_ids_by_days[60])]["blocker"] is None
        assert by_id[str(invoice_ids_by_days[60])]["case_state"] is None


def test_pagination_cursor_walks_every_invoice_without_duplicates_or_gaps(
    make_tenant: Callable[[str], tuple[UUID, UUID]],
) -> None:
    tenant_id, user_id = make_tenant()
    with admin_connection() as conn:
        customer_id = _seed_customer(conn, tenant_id)
        invoice_ids = {
            str(_seed_invoice(conn, tenant_id, customer_id, days_past_due=days))
            for days in (5, 15, 25, 35, 45)
        }

    with _client_as(user_id, tenant_id) as client:
        collected: list[str] = []
        cursor: str | None = None
        pages = 0
        while True:
            params = {"limit": 2}
            if cursor is not None:
                params["cursor"] = cursor
            response = client.get("/invoices", params=params)
            assert response.status_code == 200
            body = response.json()
            assert len(body["items"]) <= 2
            collected.extend(item["id"] for item in body["items"])
            cursor = body["next_cursor"]
            pages += 1
            if cursor is None:
                break
            assert pages < 10, "pagination did not terminate"

        assert len(collected) == len(set(collected)) == 5
        assert set(collected) == invoice_ids
        assert pages == 3  # 2 + 2 + 1


def test_invalid_cursor_returns_400(
    make_tenant: Callable[[str], tuple[UUID, UUID]],
) -> None:
    tenant_id, user_id = make_tenant()
    with _client_as(user_id, tenant_id) as client:
        response = client.get("/invoices", params={"cursor": "not-a-real-cursor"})
    assert response.status_code == 400


def test_cross_tenant_invoice_id_returns_404_not_403(
    make_tenant: Callable[[str], tuple[UUID, UUID]],
) -> None:
    tenant_a, user_a = make_tenant("Tenant A")
    tenant_b, user_b = make_tenant("Tenant B")
    with admin_connection() as conn:
        customer_b = _seed_customer(conn, tenant_b)
        invoice_b = _seed_invoice(conn, tenant_b, customer_b)

    with _client_as(user_a, tenant_a) as client:
        response = client.get(f"/invoices/{invoice_b}")
    assert response.status_code == 404

    with _client_as(user_b, tenant_b) as client:
        response = client.get(f"/invoices/{invoice_b}")
    assert response.status_code == 200


def test_unknown_invoice_id_returns_404(
    make_tenant: Callable[[str], tuple[UUID, UUID]],
) -> None:
    tenant_id, user_id = make_tenant()
    with _client_as(user_id, tenant_id) as client:
        response = client.get(f"/invoices/{uuid4()}")
    assert response.status_code == 404


def test_invoice_detail_returns_customer_and_timeline(
    make_tenant: Callable[[str], tuple[UUID, UUID]],
) -> None:
    tenant_id, user_id = make_tenant()
    with admin_connection() as conn:
        customer_id = _seed_customer(conn, tenant_id, name="Widgets Inc")
        invoice_id = _seed_invoice(
            conn,
            tenant_id,
            customer_id,
            number="INV-42",
            amount_cents=555_00,
            balance_cents=555_00,
            days_past_due=40,
        )
        _seed_case(conn, tenant_id, invoice_id, state="CONTACTED", blocker_type="forgetfulness")

    with _client_as(user_id, tenant_id) as client:
        response = client.get(f"/invoices/{invoice_id}")
    assert response.status_code == 200
    body = response.json()

    assert body["id"] == str(invoice_id)
    assert body["number"] == "INV-42"
    assert body["amount_cents"] == 55500
    assert body["balance_cents"] == 55500
    assert body["days_overdue"] == 40
    assert body["bucket"] == "31-60"
    assert body["blocker"] == "forgetfulness"
    assert body["case_state"] == "CONTACTED"
    assert body["customer"] == {"id": str(customer_id), "name": "Widgets Inc", "terms": None}

    timeline = body["timeline"]
    assert [event["kind"] for event in timeline] == ["created", "synced"]
    for event in timeline:
        assert set(event) == {"at", "kind", "summary", "ref"}
        # Every "at" must parse as a real timestamp — the LLM/UI never invents one.
        datetime.fromisoformat(event["at"])
    # Chronological: created (issued_date) strictly before synced (synced_at now()).
    assert datetime.fromisoformat(timeline[0]["at"]) <= datetime.fromisoformat(timeline[1]["at"])


def test_state_filter_narrows_to_invoices_whose_case_is_in_that_state(
    make_tenant: Callable[[str], tuple[UUID, UUID]],
) -> None:
    tenant_id, user_id = make_tenant()
    with admin_connection() as conn:
        customer_id = _seed_customer(conn, tenant_id)
        new_id = _seed_invoice(conn, tenant_id, customer_id, number="NEW", days_past_due=10)
        contacted_id = _seed_invoice(conn, tenant_id, customer_id, number="C", days_past_due=20)
        _seed_invoice(conn, tenant_id, customer_id, number="NO-CASE", days_past_due=30)
        _seed_case(conn, tenant_id, new_id, state="NEW")
        _seed_case(conn, tenant_id, contacted_id, state="CONTACTED")

    with _client_as(user_id, tenant_id) as client:
        response = client.get("/invoices", params={"state": "NEW"})
        assert response.status_code == 200
        assert [item["id"] for item in response.json()["items"]] == [str(new_id)]
        # Not a §10 state: rejected like /cases does, never silently unfiltered.
        assert client.get("/invoices", params={"state": "BOGUS"}).status_code == 422
