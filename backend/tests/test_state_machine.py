"""The collection case state machine, transcribed from planning pack §10.

`SPEC` below IS the §10 table. Every allowed row is exercised, a denied
transition from each state is proven to raise, the DB trigger is proven to
reject a raw `UPDATE ... SET state`, and every successful transition must
leave an audit row behind.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import date
from uuid import UUID, uuid4

import psycopg
import pytest

from app.engine.state import SYSTEM, Actor, Event, InvalidTransition, transition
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

# Planning pack §10, one tuple per allowed edge: (from, event, to).
SPEC: list[tuple[str, Event, str]] = [
    ("NEW", Event.DIAGNOSED, "DIAGNOSING"),
    ("DIAGNOSING", Event.DRAFT_READY, "AWAITING_APPROVAL"),
    ("DIAGNOSING", Event.ESCALATE, "HUMAN_REVIEW"),
    ("AWAITING_APPROVAL", Event.SENT, "CONTACTED"),
    ("AWAITING_APPROVAL", Event.RETRY, "DIAGNOSING"),
    ("CONTACTED", Event.REPLY_PROMISE, "PROMISE_TO_PAY"),
    ("CONTACTED", Event.REPLY_DISPUTE, "DISPUTED"),
    ("CONTACTED", Event.RETRY, "DIAGNOSING"),
    ("CONTACTED", Event.ESCALATE, "HUMAN_REVIEW"),
    ("PROMISE_TO_PAY", Event.PROMISE_KEPT, "CLOSED"),
    ("PROMISE_TO_PAY", Event.PROMISE_BROKEN, "BROKEN"),
    ("BROKEN", Event.RETRY, "DIAGNOSING"),
    ("BROKEN", Event.ESCALATE, "HUMAN_REVIEW"),
    ("DISPUTED", Event.RESUME, "CONTACTED"),
    ("DISPUTED", Event.ESCALATE, "HUMAN_REVIEW"),
    ("HUMAN_REVIEW", Event.REACTIVATE, "CONTACTED"),
    ("HUMAN_REVIEW", Event.HUMAN_CLOSE, "CLOSED"),
]
LIVE_STATES = [
    "NEW",
    "DIAGNOSING",
    "AWAITING_APPROVAL",
    "CONTACTED",
    "PROMISE_TO_PAY",
    "BROKEN",
    "DISPUTED",
    "HUMAN_REVIEW",
]
# Payment can land in any live state: every one of them closes on PAID.
SPEC += [(state, Event.PAID, "CLOSED") for state in LIVE_STATES]

# One representative denied edge per state, including the terminal one.
DENIED: list[tuple[str, Event]] = [
    ("NEW", Event.SENT),
    ("DIAGNOSING", Event.SENT),
    ("AWAITING_APPROVAL", Event.DIAGNOSED),
    ("CONTACTED", Event.DRAFT_READY),
    ("PROMISE_TO_PAY", Event.RETRY),
    ("BROKEN", Event.SENT),
    ("DISPUTED", Event.REPLY_PROMISE),
    ("HUMAN_REVIEW", Event.RETRY),
    ("CLOSED", Event.PAID),
    ("CLOSED", Event.REACTIVATE),
]


@pytest.fixture
def case_fixture() -> Iterator[tuple[UUID, UUID]]:
    """A tenant with one overdue invoice and its NEW case; returns (tenant_id, case_id)."""
    run(DATABASE_URL)
    tenant_id, customer_id, invoice_id, case_id = uuid4(), uuid4(), uuid4(), uuid4()
    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, name) values (%s, %s)", (tenant_id, "State Machine Tenant")
        )
        conn.execute(
            "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
            " values (%s, %s, %s, %s, now())",
            (customer_id, tenant_id, "c-1", "Acme"),
        )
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
                "i-1",
                "INV-1001",
                7_450_000,
                7_450_000,
                date(2026, 5, 1),
                date(2026, 6, 12),
                "open",
            ),
        )
        conn.execute(
            "insert into collection_cases (id, tenant_id, invoice_id) values (%s, %s, %s)",
            (case_id, tenant_id, invoice_id),
        )

    yield tenant_id, case_id

    with admin_connection() as conn:
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        conn.execute("delete from collection_cases where tenant_id = %s", (tenant_id,))
        conn.execute("delete from invoices where tenant_id = %s", (tenant_id,))
        conn.execute("delete from customers where tenant_id = %s", (tenant_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


def _force_state(case_id: UUID, state: str) -> None:
    """Test-only: put a case into an arbitrary state, opting into the guard."""
    with admin_connection() as conn:
        conn.execute("select set_config('app.state_transition', '1', true)")
        conn.execute("update collection_cases set state = %s where id = %s", (state, case_id))


def _state(case_id: UUID) -> tuple[str, object]:
    with admin_connection() as conn:
        row = conn.execute(
            "select state, closed_at from collection_cases where id = %s", (case_id,)
        ).fetchone()
    assert row is not None
    return row[0], row[1]


@pytest.mark.parametrize(("start", "event", "expected"), SPEC)
def test_every_allowed_transition(
    case_fixture: tuple[UUID, UUID], start: str, event: Event, expected: str
) -> None:
    tenant_id, case_id = case_fixture
    _force_state(case_id, start)

    with tenant_connection(tenant_id) as conn:
        assert transition(conn, case_id, event, actor=SYSTEM) == expected

    state, closed_at = _state(case_id)
    assert state == expected
    assert (closed_at is not None) == (expected == "CLOSED")

    with admin_connection() as conn:
        row = conn.execute(
            """
            select actor_type, action, entity_type, entity_id, before, after
            from audit_log where tenant_id = %s order by id desc limit 1
            """,
            (tenant_id,),
        ).fetchone()
    assert row is not None
    assert row[:4] == ("system", "case_transition", "collection_case", case_id)
    assert row[4] == {"state": start}
    assert row[5] == {"state": expected, "event": event.value}


@pytest.mark.parametrize(("start", "event"), DENIED)
def test_denied_transition_raises_and_leaves_state(
    case_fixture: tuple[UUID, UUID], start: str, event: Event
) -> None:
    tenant_id, case_id = case_fixture
    _force_state(case_id, start)

    with tenant_connection(tenant_id) as conn, pytest.raises(InvalidTransition):
        transition(conn, case_id, event, actor=SYSTEM)

    assert _state(case_id)[0] == start
    with admin_connection() as conn:
        count = conn.execute(
            "select count(*) from audit_log where tenant_id = %s", (tenant_id,)
        ).fetchone()
    assert count == (0,)


def test_direct_sql_state_update_is_rejected(case_fixture: tuple[UUID, UUID]) -> None:
    tenant_id, case_id = case_fixture
    for open_conn in (admin_connection, lambda: tenant_connection(tenant_id)):
        with open_conn() as conn, pytest.raises(psycopg.Error, match="transition"):
            conn.execute(
                "update collection_cases set state = 'CLOSED' where id = %s", (case_id,)
            )
    assert _state(case_id)[0] == "NEW"


def test_guard_flag_does_not_leak_past_transition(case_fixture: tuple[UUID, UUID]) -> None:
    """After transition() returns, the same transaction still cannot bypass the trigger."""
    tenant_id, case_id = case_fixture
    with tenant_connection(tenant_id) as conn:
        transition(conn, case_id, Event.DIAGNOSED, actor=Actor("user", uuid4()))
        with pytest.raises(psycopg.Error, match="transition"):
            conn.execute(
                "update collection_cases set state = 'CLOSED' where id = %s", (case_id,)
            )


def test_unknown_case_raises(case_fixture: tuple[UUID, UUID]) -> None:
    tenant_id, _ = case_fixture
    with tenant_connection(tenant_id) as conn, pytest.raises(LookupError):
        transition(conn, uuid4(), Event.DIAGNOSED, actor=SYSTEM)
