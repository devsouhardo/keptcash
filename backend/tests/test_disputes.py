"""Dispute flagging, human resolution, and role gates."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.auth import CurrentUser, current_user
from app.engine.route_reply import route_reply
from app.engine.state import SYSTEM, Event, transition
from app.main import app
from app.migrate import run
from app.queue import Job
from app.tenancy import admin_connection, tenant_connection
from app.worker import process_one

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


@dataclass(frozen=True)
class DisputeCase:
    case_id: UUID
    communication_id: UUID


@dataclass
class Scenario:
    tenant_id: UUID
    customer_id: UUID
    staff_id: UUID
    manager_id: UUID
    cases: list[DisputeCase]

    def case(self, *, reason: str) -> DisputeCase:
        invoice_id, case_id, prior_id, communication_id = uuid4(), uuid4(), uuid4(), uuid4()
        with admin_connection() as conn:
            conn.execute(
                """
                insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                      balance_cents, issued_date, due_date, po_reference, status,
                                      synced_at)
                values (%s, %s, %s, %s, %s, 12500, 12500, %s, %s, 'PO-29', 'Open', now())
                """,
                (
                    invoice_id,
                    self.tenant_id,
                    self.customer_id,
                    f"qbo-{invoice_id}",
                    f"INV-{invoice_id.hex[:8]}",
                    date(2026, 7, 1),
                    date(2026, 8, 1),
                ),
            )
            conn.execute(
                "insert into collection_cases (id, tenant_id, invoice_id, blocker_type)"
                " values (%s, %s, %s, 'billing_error')",
                (case_id, self.tenant_id, invoice_id),
            )
            conn.execute(
                "insert into communications (id, tenant_id, case_id, direction, sent_body)"
                " values (%s, %s, %s, 'outbound', 'Our invoice and PO are attached.')",
                (prior_id, self.tenant_id, case_id),
            )
            conn.execute(
                "insert into communications (id, tenant_id, case_id, direction, sent_body)"
                " values (%s, %s, %s, 'inbound', %s)",
                (communication_id, self.tenant_id, case_id, reason),
            )
        with tenant_connection(self.tenant_id) as conn:
            transition(conn, case_id, Event.DIAGNOSED, actor=SYSTEM)
            transition(conn, case_id, Event.DRAFT_READY, actor=SYSTEM)
            transition(conn, case_id, Event.SENT, actor=SYSTEM)
        created = DisputeCase(case_id, communication_id)
        self.cases.append(created)
        return created

    def state(self, case_id: UUID) -> str:
        with admin_connection() as conn:
            row = conn.execute(
                "select state from collection_cases where id = %s", (case_id,)
            ).fetchone()
        assert row is not None
        return row[0]

    def dispute(self, case_id: UUID) -> tuple[object, ...]:
        with admin_connection() as conn:
            row = conn.execute(
                """
                select reason_claimed, resolution, outcome_amount_cents, resolved_by
                from disputes
                where tenant_id = %s and case_id = %s
                order by flagged_at desc, id desc
                limit 1
                """,
                (self.tenant_id, case_id),
            ).fetchone()
        assert row is not None
        return row

    @contextmanager
    def client(self, user: CurrentUser) -> Iterator[TestClient]:
        app.dependency_overrides[current_user] = lambda: user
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
                "disputes",
                "notifications",
                "jobs",
                "communications",
                "collection_cases",
                "invoices",
                "contracts",
                "customers",
                "users",
                "roles",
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
            "insert into tenants (id, name) values (%s, 'Dispute Test Tenant')",
            (tenant_id,),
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
                staff_id,
                tenant_id,
                f"staff_{staff_id}",
                f"staff-{staff_id}@dev.local",
                staff_role,
                manager_id,
                tenant_id,
                f"manager_{manager_id}",
                f"manager-{manager_id}@dev.local",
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
    value = Scenario(tenant_id, customer_id, staff_id, manager_id, [])
    yield value
    value.cleanup()


def _user(scenario: Scenario, *, manager: bool) -> CurrentUser:
    user_id = scenario.manager_id if manager else scenario.staff_id
    role = "org:manager" if manager else "org:staff"
    return CurrentUser(
        id=user_id,
        tenant_id=scenario.tenant_id,
        clerk_user_id=f"{role}_{user_id}",
        email=f"{role}@dev.local",
        clerk_role=role,
    )


def _route_job(scenario: Scenario, dispute_case: DisputeCase) -> Job:
    return Job(
        id=uuid4(),
        tenant_id=scenario.tenant_id,
        kind="route_reply",
        payload={
            "communication_id": str(dispute_case.communication_id),
            "label": "DISPUTE",
            "confidence": 0.99,
            "extracted": {},
        },
        run_at=datetime.now(UTC),
        claimed_at=None,
        finished_at=None,
        attempts=1,
        last_error=None,
        status="running",
    )


def test_classified_dispute_job_creates_row_and_moves_case(scenario: Scenario) -> None:
    dispute_case = scenario.case(reason="The quantity delivered was short by ten units.")
    with tenant_connection(scenario.tenant_id) as conn:
        route_reply(conn, _route_job(scenario, dispute_case))
        assert process_one(conn)

    assert scenario.state(dispute_case.case_id) == "DISPUTED"
    reason, resolution, outcome, resolved_by = scenario.dispute(dispute_case.case_id)
    assert reason == "The quantity delivered was short by ten units."
    assert resolution is None and outcome is None and resolved_by is None
    with admin_connection() as conn:
        row = conn.execute(
            "select after from audit_log where tenant_id = %s and action = 'dispute_flagged'",
            (scenario.tenant_id,),
        ).fetchone()
    assert row is not None
    after = row[0]
    assert after["context"]["side_by_side"]["claimed"]["text"] == reason
    assert after["context"]["side_by_side"]["invoiced"]["amount_cents"] == 12500
    assert after["context"]["contract"]["payment_terms"] == "Net 30"
    assert after["context"]["prior_communications"][0]["body"]


def test_manual_flag_has_same_effect(scenario: Scenario) -> None:
    dispute_case = scenario.case(reason="A different customer-authored claim.")
    with scenario.client(_user(scenario, manager=False)) as client:
        response = client.post(
            f"/cases/{dispute_case.case_id}/flag-dispute",
            json={"reason_claimed": "The billed price is not the agreed price."},
        )
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "DISPUTED"
    assert scenario.state(dispute_case.case_id) == "DISPUTED"
    assert scenario.dispute(dispute_case.case_id)[0] == "The billed price is not the agreed price."


def test_manager_resolves_and_staff_is_forbidden(scenario: Scenario) -> None:
    dispute_case = scenario.case(reason="Please investigate this invoice.")
    with scenario.client(_user(scenario, manager=False)) as client:
        assert client.post(
            f"/cases/{dispute_case.case_id}/flag-dispute",
            json={"reason": "Please investigate this invoice."},
        ).status_code == 200
        response = client.post(
            f"/cases/{dispute_case.case_id}/resolve-dispute",
            json={"resolution": "Customer claim upheld", "outcome_amount_cents": 5000},
        )
    assert response.status_code == 403
    assert scenario.state(dispute_case.case_id) == "DISPUTED"

    with scenario.client(_user(scenario, manager=True)) as client:
        response = client.post(
            f"/cases/{dispute_case.case_id}/resolve-dispute",
            json={"resolution": "Customer claim upheld", "outcome_amount_cents": 5000},
        )
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "CONTACTED"
    assert scenario.state(dispute_case.case_id) == "CONTACTED"
    reason, resolution, outcome, resolved_by = scenario.dispute(dispute_case.case_id)
    assert reason == "Please investigate this invoice."
    assert resolution == "Customer claim upheld"
    assert outcome == 5000
    assert resolved_by == scenario.manager_id


def test_manager_can_resolve_by_escalating(scenario: Scenario) -> None:
    dispute_case = scenario.case(reason="This should be reviewed by a controller.")
    with scenario.client(_user(scenario, manager=False)) as client:
        assert client.post(
            f"/cases/{dispute_case.case_id}/flag-dispute",
            json={"reason": "This should be reviewed by a controller."},
        ).status_code == 200
    with scenario.client(_user(scenario, manager=True)) as client:
        response = client.post(
            f"/cases/{dispute_case.case_id}/resolve-dispute",
            json={
                "resolution": "Unable to validate the claim",
                "outcome_amount_cents": 0,
                "escalate": True,
            },
        )
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "HUMAN_REVIEW"
    assert scenario.state(dispute_case.case_id) == "HUMAN_REVIEW"
