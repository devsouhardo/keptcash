"""Case opener (#17): overdue invoices become NEW → DIAGNOSING cases, once.

Plus the `GET /cases` work queue and `GET /cases/{id}` detail it feeds.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app.auth import CurrentUser, current_user
from app.engine.opener import open_cases
from app.main import app
from app.migrate import run
from app.queue import Job
from app.tenancy import admin_connection, tenant_connection
from app.worker import HANDLERS, RECURRING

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


@pytest.fixture
def tenant(request: pytest.FixtureRequest) -> Iterator[tuple[UUID, UUID]]:
    """A tenant + staff user; optional `settings` via indirect parametrize."""
    run(DATABASE_URL)
    settings = getattr(request, "param", {})
    tenant_id, role_id, user_id = uuid4(), uuid4(), uuid4()
    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, clerk_org_id, name, settings) values (%s, %s, %s, %s)",
            (tenant_id, f"org_{uuid4().hex}", "Opener Tenant", Jsonb(settings)),
        )
        conn.execute(
            "insert into roles (id, tenant_id, clerk_role, name, rank)"
            " values (%s, %s, 'org:staff', 'staff', 10)",
            (role_id, tenant_id),
        )
        conn.execute(
            "insert into users (id, tenant_id, clerk_user_id, email, role_id)"
            " values (%s, %s, %s, %s, %s)",
            (user_id, tenant_id, f"user_{uuid4().hex}", f"{uuid4().hex}@dev.local", role_id),
        )

    yield tenant_id, user_id

    with admin_connection() as conn:
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        for table in (
            "jobs",
            "disputes",
            "collection_cases",
            "invoices",
            "customers",
            "integrations",
            "users",
            "roles",
        ):
            conn.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


def _customer(conn: psycopg.Connection[Any], tenant_id: UUID, name: str = "Acme Co") -> UUID:
    customer_id = uuid4()
    conn.execute(
        "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
        " values (%s, %s, %s, %s, now())",
        (customer_id, tenant_id, f"cust-{uuid4().hex}", name),
    )
    return customer_id


def _invoice(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    customer_id: UUID,
    *,
    days_past_due: int,
    balance_cents: int = 10_000,
    number: str | None = None,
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
            number or f"INV-{uuid4().hex[:6]}",
            10_000,
            balance_cents,
            _due(days_past_due + 30),
            _due(days_past_due),
        ),
    )
    return invoice_id


def _run_opener(tenant_id: UUID) -> None:
    job = Job(
        id=uuid4(),
        tenant_id=tenant_id,
        kind="open_cases",
        payload={},
        run_at=datetime.now(UTC),
        claimed_at=None,
        finished_at=None,
        attempts=1,
        last_error=None,
        status="running",
    )
    with tenant_connection(tenant_id) as conn:
        open_cases(conn, job)


def _cases(tenant_id: UUID) -> dict[UUID, str]:
    with admin_connection() as conn:
        rows = conn.execute(
            "select invoice_id, state from collection_cases where tenant_id = %s", (tenant_id,)
        ).fetchall()
    return {row[0]: row[1] for row in rows}


def _jobs(tenant_id: UUID, kind: str) -> list[dict[str, object]]:
    with admin_connection() as conn:
        rows = conn.execute(
            "select payload from jobs where tenant_id = %s and kind = %s order by run_at",
            (tenant_id, kind),
        ).fetchall()
    return [row[0] for row in rows]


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


def test_registered_as_recurring_worker_job() -> None:
    assert HANDLERS["open_cases"] is open_cases
    assert "open_cases" in RECURRING


def test_overdue_invoice_opens_a_case_and_queues_diagnosis(tenant: tuple[UUID, UUID]) -> None:
    tenant_id, _ = tenant
    with admin_connection() as conn:
        customer_id = _customer(conn, tenant_id)
        overdue = _invoice(conn, tenant_id, customer_id, days_past_due=10)
        paid = _invoice(conn, tenant_id, customer_id, days_past_due=40, balance_cents=0)
        current = _invoice(conn, tenant_id, customer_id, days_past_due=-5)

    _run_opener(tenant_id)

    assert _cases(tenant_id) == {overdue: "DIAGNOSING"}
    assert paid not in _cases(tenant_id) and current not in _cases(tenant_id)

    with admin_connection() as conn:
        case_id = conn.execute(
            "select id from collection_cases where invoice_id = %s", (overdue,)
        ).fetchone()
        actions = conn.execute(
            "select action from audit_log where tenant_id = %s and entity_id = %s order by id",
            (tenant_id, case_id[0] if case_id else None),
        ).fetchall()
    assert case_id is not None
    assert _jobs(tenant_id, "diagnose_case") == [{"case_id": str(case_id[0])}]
    assert [a[0] for a in actions] == ["case_opened", "case_transition"]


def test_running_twice_does_not_duplicate(tenant: tuple[UUID, UUID]) -> None:
    tenant_id, _ = tenant
    with admin_connection() as conn:
        customer_id = _customer(conn, tenant_id)
        overdue = _invoice(conn, tenant_id, customer_id, days_past_due=10)

    _run_opener(tenant_id)
    _run_opener(tenant_id)

    assert list(_cases(tenant_id)) == [overdue]
    assert len(_jobs(tenant_id, "diagnose_case")) == 1


def test_default_threshold_is_three_days(tenant: tuple[UUID, UUID]) -> None:
    tenant_id, _ = tenant
    with admin_connection() as conn:
        customer_id = _customer(conn, tenant_id)
        two_days = _invoice(conn, tenant_id, customer_id, days_past_due=2)
        three_days = _invoice(conn, tenant_id, customer_id, days_past_due=3)

    _run_opener(tenant_id)

    cases = _cases(tenant_id)
    assert three_days in cases
    assert two_days not in cases


@pytest.mark.parametrize("tenant", [{"min_days_overdue": 15}], indirect=True)
def test_tenant_threshold_is_respected(tenant: tuple[UUID, UUID]) -> None:
    tenant_id, _ = tenant
    with admin_connection() as conn:
        customer_id = _customer(conn, tenant_id)
        ten_days = _invoice(conn, tenant_id, customer_id, days_past_due=10)
        twenty_days = _invoice(conn, tenant_id, customer_id, days_past_due=20)

    _run_opener(tenant_id)

    assert _cases(tenant_id) == {twenty_days: "DIAGNOSING"}
    assert ten_days not in _cases(tenant_id)


def test_customer_with_open_dispute_is_skipped_and_noted(tenant: tuple[UUID, UUID]) -> None:
    tenant_id, _ = tenant
    with admin_connection() as conn:
        disputed_customer = _customer(conn, tenant_id, "Disputing Co")
        clean_customer = _customer(conn, tenant_id, "Clean Co")
        disputed_invoice = _invoice(conn, tenant_id, disputed_customer, days_past_due=30)
        conn.execute(
            "insert into integrations (tenant_id, provider, oauth_tokens, status)"
            " values (%s, 'qbo', %s, 'connected')",
            (tenant_id, b""),
        )
    _run_opener(tenant_id)
    with admin_connection() as conn:
        case_id = conn.execute(
            "select id from collection_cases where invoice_id = %s", (disputed_invoice,)
        ).fetchone()
        assert case_id is not None
        conn.execute(
            "insert into disputes (tenant_id, case_id, reason_claimed) values (%s, %s, %s)",
            (tenant_id, case_id[0], "wrong amount"),
        )
        second_disputed = _invoice(conn, tenant_id, disputed_customer, days_past_due=12)
        clean_invoice = _invoice(conn, tenant_id, clean_customer, days_past_due=12)

    _run_opener(tenant_id)

    cases = _cases(tenant_id)
    assert clean_invoice in cases
    assert second_disputed not in cases
    with admin_connection() as conn:
        health = conn.execute(
            "select sync_health from integrations where tenant_id = %s and provider = 'qbo'",
            (tenant_id,),
        ).fetchone()
    assert health is not None
    assert health[0]["open_cases_skipped"] == [
        {"invoice_id": str(second_disputed), "reason": "customer has an open dispute"}
    ]


def test_cases_api_lists_priority_queue_and_detail(tenant: tuple[UUID, UUID]) -> None:
    tenant_id, user_id = tenant
    with admin_connection() as conn:
        customer_id = _customer(conn, tenant_id)
        small_old = _invoice(conn, tenant_id, customer_id, days_past_due=40, balance_cents=500)
        big_old = _invoice(conn, tenant_id, customer_id, days_past_due=40, balance_cents=90_000)
        big_new = _invoice(
            conn, tenant_id, customer_id, days_past_due=5, balance_cents=500_000, number="INV-77"
        )
    _run_opener(tenant_id)

    with _client_as(user_id, tenant_id) as client:
        response = client.get("/cases")
        assert response.status_code == 200
        body = response.json()
        # days-overdue desc, then balance desc within the same age.
        assert [item["invoice"]["id"] for item in body["items"]] == [
            str(big_old),
            str(small_old),
            str(big_new),
        ]
        assert body["counts"] == {"DIAGNOSING": 3}
        assert client.get("/cases", params={"state": "NEW"}).json()["items"] == []
        assert client.get("/cases", params={"state": "BOGUS"}).status_code == 422

        case_id = body["items"][2]["id"]
        detail = client.get(f"/cases/{case_id}").json()
        assert detail["state"] == "DIAGNOSING"
        assert detail["invoice"]["number"] == "INV-77"
        assert detail["invoice"]["balance_cents"] == 500_000
        assert detail["customer"]["name"] == "Acme Co"
        assert detail["days_overdue"] == 5
        assert detail["blocker_type"] is None
        assert detail["evidence"] == []

    # Another tenant cannot see it — 404, never 403.
    other_tenant, other_user = uuid4(), uuid4()
    with admin_connection() as conn:
        conn.execute("insert into tenants (id, name) values (%s, %s)", (other_tenant, "Other"))
    try:
        with _client_as(other_user, other_tenant) as client:
            assert client.get(f"/cases/{case_id}").status_code == 404
            assert client.get("/cases").json() == {"items": [], "counts": {}}
    finally:
        with admin_connection() as conn:
            conn.execute("delete from tenants where id = %s", (other_tenant,))
