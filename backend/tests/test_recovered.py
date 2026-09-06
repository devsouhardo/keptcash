"""$ recovered attribution + GET /analytics (#32).

The attribution rule lives in `app.engine.matching.attributed_recovery_cents`
and fires once, inside `apply_match`, when a case closes via PAID. These tests
pin its four edge cases, the edit-rate math, and the analytics payload shape.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app.auth import CurrentUser, current_user
from app.engine.matching import apply_match
from app.engine.state import SYSTEM, Event, transition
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

PAID_ON = date(2026, 2, 20)


class Tenant:
    """A tenant with a staff user and one customer, plus row seeders."""

    def __init__(self) -> None:
        self.tenant_id, self.user_id, role_id, self.customer_id = uuid4(), uuid4(), uuid4(), uuid4()
        with admin_connection() as conn:
            conn.execute(
                "insert into tenants (id, clerk_org_id, name) values (%s, %s, 'Recovered T')",
                (self.tenant_id, f"org_{uuid4().hex}"),
            )
            conn.execute(
                "insert into roles (id, tenant_id, clerk_role, name, rank)"
                " values (%s, %s, 'org:staff', 'staff', 10)",
                (role_id, self.tenant_id),
            )
            conn.execute(
                "insert into users (id, tenant_id, clerk_user_id, email, role_id)"
                " values (%s, %s, %s, %s, %s)",
                (
                    self.user_id,
                    self.tenant_id,
                    f"user_{uuid4().hex}",
                    f"{uuid4().hex}@dev.local",
                    role_id,
                ),
            )
            conn.execute(
                "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
                " values (%s, %s, %s, 'Acme Co', now())",
                (self.customer_id, self.tenant_id, f"c-{uuid4()}"),
            )

    def case(self, balance_cents: int) -> tuple[UUID, UUID]:
        """An overdue invoice with a case already in CONTACTED (no communications rows)."""
        invoice_id, case_id = uuid4(), uuid4()
        with admin_connection() as conn:
            conn.execute(
                """
                insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                      balance_cents, issued_date, due_date, status, synced_at)
                values (%s, %s, %s, %s, %s, %s, %s, '2026-01-01', '2026-02-01', 'Open', now())
                """,
                (
                    invoice_id,
                    self.tenant_id,
                    self.customer_id,
                    f"i-{invoice_id}",
                    f"INV-{invoice_id.hex[:6]}",
                    balance_cents,
                    balance_cents,
                ),
            )
            conn.execute(
                "insert into collection_cases (id, tenant_id, invoice_id, blocker_type)"
                " values (%s, %s, %s, 'forgetfulness')",
                (case_id, self.tenant_id, invoice_id),
            )
        with tenant_connection(self.tenant_id) as conn:
            for event in (Event.DIAGNOSED, Event.DRAFT_READY, Event.SENT):
                transition(conn, case_id, event, actor=SYSTEM)
        return invoice_id, case_id

    def sent_draft(
        self,
        case_id: UUID,
        *,
        drafted_at: datetime,
        approved_at: datetime | None,
        edited: bool = False,
    ) -> None:
        """An AI draft (`draft_body`) the human sent (`sent_body` + approval) or left unsent."""
        comm_id = uuid4()
        draft = "Subject: Invoice\n\nPlease pay."
        with admin_connection() as conn:
            conn.execute(
                """
                insert into communications (id, tenant_id, case_id, direction, draft_body,
                                            sent_body, occurred_at)
                values (%s, %s, %s, 'outbound', %s, %s, %s)
                """,
                (
                    comm_id,
                    self.tenant_id,
                    case_id,
                    draft,
                    None if approved_at is None else (draft + " Thanks!" if edited else draft),
                    drafted_at,
                ),
            )
            if approved_at is not None:
                conn.execute(
                    """
                    insert into approvals (tenant_id, case_id, communication_id, action_type,
                                           decided_by, decided_at, decision, was_edited)
                    values (%s, %s, %s, 'send_email', %s, %s, 'approved', %s)
                    """,
                    (self.tenant_id, case_id, comm_id, self.user_id, approved_at, edited),
                )

    def inbound(self, case_id: UUID) -> None:
        with admin_connection() as conn:
            conn.execute(
                "insert into communications (tenant_id, case_id, direction, sent_body)"
                " values (%s, %s, 'inbound', 'we will pay')",
                (self.tenant_id, case_id),
            )

    def pay(self, invoice_id: UUID, amount_cents: int, received: date = PAID_ON) -> int:
        """Sync a payment and apply it through the shared `apply_match`; returns the new balance."""
        payment_id = uuid4()
        with admin_connection() as conn:
            conn.execute(
                """
                insert into payments (id, tenant_id, customer_id, qbo_id, amount_cents,
                                      received_date, payload, synced_at)
                values (%s, %s, %s, %s, %s, %s, %s, now())
                """,
                (
                    payment_id,
                    self.tenant_id,
                    self.customer_id,
                    f"p-{payment_id}",
                    amount_cents,
                    received,
                    Jsonb({}),
                ),
            )
        with tenant_connection(self.tenant_id) as conn:
            return apply_match(conn, payment_id, invoice_id, matched_by="exact", actor=SYSTEM)

    def recovered(self, case_id: UUID) -> int:
        with admin_connection() as conn:
            row = conn.execute(
                "select state, recovered_cents from collection_cases where id = %s", (case_id,)
            ).fetchone()
        assert row is not None and row[0] == "CLOSED"
        return row[1]

    @contextmanager
    def client(self) -> Iterator[TestClient]:
        app.dependency_overrides[current_user] = lambda: CurrentUser(
            id=self.user_id,
            tenant_id=self.tenant_id,
            clerk_user_id="user_test",
            email="s@dev.local",
            clerk_role="org:staff",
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
                "jobs",
                "approvals",
                "promises_to_pay",
                "communications",
                "payments",
                "collection_cases",
                "invoices",
                "customers",
                "users",
                "roles",
            ):
                conn.execute(f"delete from {table} where tenant_id = %s", (self.tenant_id,))
            conn.execute("delete from tenants where id = %s", (self.tenant_id,))


@pytest.fixture
def t() -> Iterator[Tenant]:
    run(DATABASE_URL)
    tenant = Tenant()
    yield tenant
    tenant.cleanup()


def _ts(day: int, hour: int = 9) -> datetime:
    return datetime(2026, 2, day, hour, tzinfo=UTC)


def test_qualifying_close_stores_recovered_and_shows_on_dashboard(t: Tenant) -> None:
    invoice_id, case_id = t.case(50_000)
    t.sent_draft(case_id, drafted_at=_ts(5), approved_at=_ts(6))
    t.case(30_000)  # a second worked invoice, still open: the rate denominator

    assert t.pay(invoice_id, 50_000) == 0
    assert t.recovered(case_id) == 50_000

    with t.client() as client:
        dashboard = client.get("/dashboard").json()
        analytics = client.get("/analytics").json()
    assert dashboard["recovered_cents"] == 50_000
    assert analytics["recovered_cents"] == 50_000
    assert analytics["recovery_rate"] == 0.625  # 50_000 / 80_000 worked
    assert analytics["cases_by_state"]["CLOSED"] == 1
    assert analytics["cases_by_state"]["CONTACTED"] == 1
    assert sum(b["recovered_cents"] for b in analytics["recovered_weekly"]) == 50_000
    assert len(analytics["dso_trend"]) == 12
    assert analytics["dso_trend"][-1]["dso_days"] == dashboard["dso_days"]


def test_partial_then_final_payment_attributes_the_full_paid_amount(t: Tenant) -> None:
    invoice_id, case_id = t.case(50_000)
    t.sent_draft(case_id, drafted_at=_ts(5), approved_at=_ts(6))

    assert t.pay(invoice_id, 20_000, received=date(2026, 2, 10)) == 30_000
    assert t.pay(invoice_id, 30_000) == 0
    assert t.recovered(case_id) == 50_000


def test_human_close_does_not_count(t: Tenant) -> None:
    invoice_id, case_id = t.case(50_000)
    t.sent_draft(case_id, drafted_at=_ts(5), approved_at=_ts(6))
    with tenant_connection(t.tenant_id) as conn:
        transition(conn, case_id, Event.ESCALATE, actor=SYSTEM)
        transition(conn, case_id, Event.HUMAN_CLOSE, actor=SYSTEM)

    assert t.pay(invoice_id, 50_000) == 0
    assert t.recovered(case_id) == 0


def test_zero_contact_does_not_count(t: Tenant) -> None:
    invoice_id, case_id = t.case(50_000)
    t.sent_draft(case_id, drafted_at=_ts(5), approved_at=None)  # drafted, never sent
    t.inbound(case_id)  # the customer wrote to us; that is not our outreach

    assert t.pay(invoice_id, 50_000) == 0
    assert t.recovered(case_id) == 0


def test_draft_sent_after_the_payment_date_does_not_count(t: Tenant) -> None:
    invoice_id, case_id = t.case(50_000)
    # Drafted before the payment but only approved/sent after it: the email
    # cannot have caused the money, so it does not count.
    t.sent_draft(case_id, drafted_at=_ts(15), approved_at=_ts(25))
    t.sent_draft(case_id, drafted_at=_ts(20, 8), approved_at=_ts(20, 10))  # same day as payment

    assert t.pay(invoice_id, 50_000) == 0
    assert t.recovered(case_id) == 0


def test_edit_rate_is_the_share_of_sent_drafts_sent_verbatim(t: Tenant) -> None:
    _, case_id = t.case(50_000)
    t.sent_draft(case_id, drafted_at=_ts(1), approved_at=_ts(2))
    t.sent_draft(case_id, drafted_at=_ts(3), approved_at=_ts(4))
    t.sent_draft(case_id, drafted_at=_ts(5), approved_at=_ts(6), edited=True)
    t.sent_draft(case_id, drafted_at=_ts(7), approved_at=None)  # unsent: not in the ratio
    t.inbound(case_id)  # inbound: not a draft

    with t.client() as client:
        analytics = client.get("/analytics").json()
    assert analytics["edit_rate"] == 0.667  # 2 of 3 sent drafts went out verbatim


def test_empty_tenant_returns_the_full_shape_with_zeros(t: Tenant) -> None:
    with t.client() as client:
        analytics = client.get("/analytics").json()
    assert analytics["recovered_cents"] == 0
    assert analytics["recovery_rate"] == 0.0
    assert analytics["edit_rate"] == 0.0
    assert set(analytics["cases_by_state"]) == {
        "NEW",
        "DIAGNOSING",
        "AWAITING_APPROVAL",
        "CONTACTED",
        "PROMISE_TO_PAY",
        "BROKEN",
        "DISPUTED",
        "HUMAN_REVIEW",
        "CLOSED",
    }
    assert all(v == 0 for v in analytics["cases_by_state"].values())
    assert len(analytics["recovered_weekly"]) == len(analytics["dso_trend"]) == 12
    assert all(b["recovered_cents"] == 0 for b in analytics["recovered_weekly"])
