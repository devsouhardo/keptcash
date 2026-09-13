"""Disputes queue + detail API (#30): GET /disputes and GET /disputes/{id}.

Resolution itself is already covered by test_disputes.py's
POST /cases/{id}/resolve-dispute tests; this file covers the read side the
frontend queue and detail screens need.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.auth import CurrentUser, current_user
from app.engine.disputes import create_dispute
from app.engine.state import SYSTEM, Actor, Event, transition
from app.main import app
from app.migrate import run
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


@dataclass
class Scenario:
    tenant_id: UUID
    customer_id: UUID
    staff_id: UUID
    manager_id: UUID

    def case(self, *, number: str) -> UUID:
        invoice_id, case_id = uuid4(), uuid4()
        with admin_connection() as conn:
            conn.execute(
                """
                insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                      balance_cents, issued_date, due_date, po_reference, status,
                                      synced_at)
                values (%s, %s, %s, %s, %s, 12500, 12500, %s, %s, 'PO-30', 'Open', now())
                """,
                (
                    invoice_id, self.tenant_id, self.customer_id, f"qbo-{invoice_id}", number,
                    date(2026, 7, 1), date(2026, 8, 1),
                ),
            )
            conn.execute(
                "insert into collection_cases (id, tenant_id, invoice_id) values (%s, %s, %s)",
                (case_id, self.tenant_id, invoice_id),
            )
        with tenant_connection(self.tenant_id) as conn:
            transition(conn, case_id, Event.DIAGNOSED, actor=SYSTEM)
            transition(conn, case_id, Event.DRAFT_READY, actor=SYSTEM)
            transition(conn, case_id, Event.SENT, actor=SYSTEM)
        return case_id

    def flag(self, case_id: UUID, reason: str) -> UUID:
        with tenant_connection(self.tenant_id) as conn:
            dispute_id, _ = create_dispute(
                conn, self.tenant_id, case_id, reason, actor=Actor("user", self.staff_id)
            )
        return dispute_id

    @contextmanager
    def client(self, *, manager: bool = False) -> Iterator[TestClient]:
        role = "org:manager" if manager else "org:staff"
        user_id = self.manager_id if manager else self.staff_id
        app.dependency_overrides[current_user] = lambda: CurrentUser(
            id=user_id,
            tenant_id=self.tenant_id,
            clerk_user_id=f"{role}_{user_id}",
            email=f"{role}@dev.local",
            clerk_role=role,
        )
        try:
            yield TestClient(app)
        finally:
            app.dependency_overrides.pop(current_user, None)

    def cleanup(self) -> None:
        with admin_connection() as conn:
            conn.execute("alter table audit_log disable trigger audit_log_append_only")
            try:
                conn.execute("delete from audit_log where tenant_id = %s", (self.tenant_id,))
            finally:
                conn.execute("alter table audit_log enable trigger audit_log_append_only")
            for table in (
                "disputes", "notifications", "jobs", "communications", "collection_cases",
                "invoices", "contracts", "customers", "users", "roles",
            ):
                conn.execute(f"delete from {table} where tenant_id = %s", (self.tenant_id,))
            conn.execute("delete from tenants where id = %s", (self.tenant_id,))


@pytest.fixture
def scenario() -> Iterator[Scenario]:
    run(DATABASE_URL)
    tenant_id, customer_id, staff_id, manager_id = uuid4(), uuid4(), uuid4(), uuid4()
    staff_role, manager_role = uuid4(), uuid4()
    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, name) values (%s, 'Disputes API Tenant')", (tenant_id,)
        )
        conn.execute(
            "insert into roles (id, tenant_id, clerk_role, name, rank)"
            " values (%s, %s, 'org:staff', 'staff', 10),"
            "        (%s, %s, 'org:manager', 'manager', 20)",
            (staff_role, tenant_id, manager_role, tenant_id),
        )
        conn.execute(
            "insert into users (id, tenant_id, clerk_user_id, email, role_id)"
            " values (%s, %s, %s, %s, %s), (%s, %s, %s, %s, %s)",
            (
                staff_id, tenant_id, f"staff_{staff_id}", f"staff-{staff_id}@dev.local", staff_role,
                manager_id, tenant_id, f"manager_{manager_id}", f"manager-{manager_id}@dev.local",
                manager_role,
            ),
        )
        conn.execute(
            "insert into customers (id, tenant_id, qbo_id, name, terms, synced_at)"
            " values (%s, %s, %s, 'Dispute Customer', 'Net 30', now())",
            (customer_id, tenant_id, f"customer-{customer_id}"),
        )
        conn.execute(
            "insert into contracts (tenant_id, customer_id, title, payment_terms)"
            " values (%s, %s, 'Master agreement', 'Net 30')",
            (tenant_id, customer_id),
        )
    value = Scenario(tenant_id, customer_id, staff_id, manager_id)
    yield value
    value.cleanup()


def test_queue_lists_open_disputes_oldest_first(scenario: Scenario) -> None:
    case_a = scenario.case(number="INV-A")
    case_b = scenario.case(number="INV-B")
    scenario.flag(case_a, "Short shipment.")
    scenario.flag(case_b, "Price mismatch.")

    with scenario.client() as client:
        r = client.get("/disputes")
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [item["case_id"] for item in items] == [str(case_a), str(case_b)]
    assert items[0]["reason_claimed"] == "Short shipment."
    assert items[0]["invoice"]["number"] == "INV-A"
    assert items[0]["customer"]["name"] == "Dispute Customer"
    assert items[0]["state"] == "DISPUTED"


def test_resolved_disputes_are_excluded_from_the_open_queue(scenario: Scenario) -> None:
    case_id = scenario.case(number="INV-C")
    scenario.flag(case_id, "Wrong PO.")
    with scenario.client(manager=True) as client:
        assert client.post(
            f"/cases/{case_id}/resolve-dispute",
            json={"resolution": "Confirmed correct PO", "outcome_amount_cents": 0},
        ).status_code == 200

    with scenario.client() as client:
        r = client.get("/disputes")
    assert r.json()["items"] == []


def test_detail_carries_prepared_context_and_case(scenario: Scenario) -> None:
    case_id = scenario.case(number="INV-D")
    dispute_id = scenario.flag(case_id, "The quantity delivered was short.")

    with scenario.client() as client:
        r = client.get(f"/disputes/{dispute_id}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["case_id"] == str(case_id)
    assert body["reason_claimed"] == "The quantity delivered was short."
    assert body["resolution"] is None
    assert body["case"]["state"] == "DISPUTED"
    assert body["case"]["invoice"]["number"] == "INV-D"
    assert body["context"]["side_by_side"]["claimed"]["text"] == "The quantity delivered was short."
    assert body["context"]["contract"]["payment_terms"] == "Net 30"


def test_unknown_dispute_is_404(scenario: Scenario) -> None:
    with scenario.client() as client:
        r = client.get(f"/disputes/{uuid4()}")
    assert r.status_code == 404


def test_staff_can_read_the_queue_and_detail_read_only(scenario: Scenario) -> None:
    case_id = scenario.case(number="INV-E")
    dispute_id = scenario.flag(case_id, "Please review.")
    with scenario.client(manager=False) as client:
        assert client.get("/disputes").status_code == 200
        assert client.get(f"/disputes/{dispute_id}").status_code == 200
        # Staff can read, but resolving is still manager-only (test_disputes.py covers this too).
        forbidden = client.post(
            f"/cases/{case_id}/resolve-dispute",
            json={"resolution": "x", "outcome_amount_cents": 0},
        )
    assert forbidden.status_code == 403
