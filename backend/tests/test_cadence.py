"""Collection cadence scheduler coverage (#28)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.engine import cadence
from app.engine.cadence import run_cadence
from app.engine.state import SYSTEM, Event, transition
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

ANCHOR = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


@dataclass(frozen=True)
class Scenario:
    tenant_id: UUID
    case_id: UUID
    anchor: datetime = ANCHOR


@pytest.fixture
def scenario() -> Iterator[Scenario]:
    run(DATABASE_URL)
    tenant_id, customer_id, invoice_id, case_id = uuid4(), uuid4(), uuid4(), uuid4()
    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, name, settings) values (%s, %s, %s)",
            (tenant_id, "Cadence Test", Jsonb({})),
        )
        conn.execute(
            "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
            " values (%s, %s, %s, 'Acme', now())",
            (customer_id, tenant_id, f"cadence-{customer_id}"),
        )
        conn.execute(
            """
            insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                  balance_cents, issued_date, due_date, status, synced_at)
            values (%s, %s, %s, %s, 'INV-CADENCE', 10000, 10000, %s, %s, 'Open', now())
            """,
            (
                invoice_id,
                tenant_id,
                customer_id,
                f"cadence-{invoice_id}",
                ANCHOR.date() - timedelta(days=30),
                ANCHOR.date() - timedelta(days=1),
            ),
        )
        conn.execute(
            "insert into collection_cases (id, tenant_id, invoice_id) values (%s, %s, %s)",
            (case_id, tenant_id, invoice_id),
        )
        communication_id = uuid4()
        conn.execute(
            """
            insert into communications
              (id, tenant_id, case_id, direction, gmail_message_id, sent_body, occurred_at)
            values (%s, %s, %s, 'outbound', 'cadence-sent', 'Subject: overdue', %s)
            """,
            (communication_id, tenant_id, case_id, ANCHOR),
        )
        conn.execute(
            """
            insert into audit_log
              (tenant_id, actor_type, action, entity_type, entity_id, after, at)
            values (%s, 'system', 'email_sent', 'communication', %s, %s, %s)
            """,
            (tenant_id, communication_id, Jsonb({"domain": "example.test"}), ANCHOR),
        )

    with tenant_connection(tenant_id) as conn:
        transition(conn, case_id, Event.DIAGNOSED, actor=SYSTEM)
        transition(conn, case_id, Event.DRAFT_READY, actor=SYSTEM)
        transition(conn, case_id, Event.SENT, actor=SYSTEM)

    scenario = Scenario(tenant_id, case_id)
    yield scenario

    with admin_connection() as conn:
        conn.execute("delete from jobs where tenant_id = %s", (tenant_id,))
        conn.execute("delete from collection_actions where tenant_id = %s", (tenant_id,))
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        for table in (
            "communications",
            "collection_cases",
            "invoices",
            "customers",
        ):
            conn.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


def _job(tenant_id: UUID) -> Job:
    return Job(
        id=uuid4(),
        tenant_id=tenant_id,
        kind="run_cadence",
        payload={},
        run_at=datetime.now(UTC),
        claimed_at=None,
        finished_at=None,
        attempts=1,
        last_error=None,
        status="running",
    )


def _run(scenario: Scenario, at: datetime) -> None:
    cadence._now = at
    with tenant_connection(scenario.tenant_id) as conn:
        run_cadence(conn, _job(scenario.tenant_id))


def _actions(scenario: Scenario) -> list[tuple[Any, ...]]:
    with admin_connection() as conn:
        return conn.execute(
            """
            select action_type, scheduled_for, status, executed_at
            from collection_actions
            where tenant_id = %s and case_id = %s
            order by scheduled_for, id
            """,
            (scenario.tenant_id, scenario.case_id),
        ).fetchall()


def _jobs(scenario: Scenario) -> list[tuple[str, dict[str, object]]]:
    with admin_connection() as conn:
        return conn.execute(
            "select kind, payload from jobs where tenant_id = %s order by run_at, id",
            (scenario.tenant_id,),
        ).fetchall()


def _state(scenario: Scenario) -> str:
    with admin_connection() as conn:
        row = conn.execute(
            "select state from collection_cases where tenant_id = %s and id = %s",
            (scenario.tenant_id, scenario.case_id),
        ).fetchone()
    assert row is not None
    return row[0]


def test_each_boundary_fires_once_when_scheduler_runs_repeatedly(scenario: Scenario) -> None:
    at_boundary = scenario.anchor + timedelta(days=7)

    _run(scenario, at_boundary)
    _run(scenario, at_boundary)

    actions = _actions(scenario)
    followups = [row for row in actions if row[0] == "followup"]
    assert len(followups) == 1
    assert followups[0][2] == "executed"
    assert _jobs(scenario) == [("diagnose_case", {"case_id": str(scenario.case_id)})]


def test_leaving_contacted_suspends_pending_actions(scenario: Scenario) -> None:
    _run(scenario, scenario.anchor)

    with tenant_connection(scenario.tenant_id) as conn:
        transition(conn, scenario.case_id, Event.REPLY_PROMISE, actor=SYSTEM)

    actions = _actions(scenario)
    assert actions[0][2] == "executed"
    assert {row[2] for row in actions[1:]} == {"suspended"}
    assert _state(scenario) == "PROMISE_TO_PAY"


def test_resuming_contacted_does_not_catch_up_suspended_boundaries(scenario: Scenario) -> None:
    _run(scenario, scenario.anchor)
    with tenant_connection(scenario.tenant_id) as conn:
        transition(conn, scenario.case_id, Event.REPLY_DISPUTE, actor=SYSTEM)
        transition(conn, scenario.case_id, Event.RESUME, actor=SYSTEM)

    _run(scenario, scenario.anchor + timedelta(days=30))

    assert _state(scenario) == "CONTACTED"
    assert _jobs(scenario) == []
    assert {row[2] for row in _actions(scenario)[1:4]} == {"suspended"}
    assert _actions(scenario)[4][2] == "executed"
    assert _actions(scenario)[5][2] == "scheduled"

    _run(scenario, scenario.anchor + timedelta(days=45))

    assert _state(scenario) == "HUMAN_REVIEW"
    assert _jobs(scenario) == []
    assert _actions(scenario)[5][0:3] == (
        "human_review",
        scenario.anchor + timedelta(days=45),
        "executed",
    )


def test_a_real_resend_supersedes_the_prior_anchors_stale_boundaries(scenario: Scenario) -> None:
    """A follow-up that's actually sent re-anchors the schedule; the old
    anchor's un-fired future boundaries must not linger and fire later."""

    _run(scenario, scenario.anchor + timedelta(days=7))
    assert _state(scenario) == "DIAGNOSING"

    with tenant_connection(scenario.tenant_id) as conn:
        transition(conn, scenario.case_id, Event.DRAFT_READY, actor=SYSTEM)
        transition(conn, scenario.case_id, Event.SENT, actor=SYSTEM)
    assert _state(scenario) == "CONTACTED"

    resend_at = scenario.anchor + timedelta(days=32)
    resend_id = uuid4()
    with admin_connection() as conn:
        conn.execute(
            """
            insert into communications
              (id, tenant_id, case_id, direction, gmail_message_id, sent_body, occurred_at)
            values (%s, %s, %s, 'outbound', 'cadence-resend', 'Subject: still overdue', %s)
            """,
            (resend_id, scenario.tenant_id, scenario.case_id, resend_at),
        )
        conn.execute(
            """
            insert into audit_log
              (tenant_id, actor_type, action, entity_type, entity_id, after, at)
            values (%s, 'system', 'email_sent', 'communication', %s, %s, %s)
            """,
            (scenario.tenant_id, resend_id, Jsonb({"domain": "example.test"}), resend_at),
        )

    _run(scenario, resend_at)

    # Original anchor's day-14/21/30/45 boundaries were still pending when the
    # resend landed (day 32 > day 30) — they must be cancelled, not left to
    # fire alongside (or instead of) the new anchor's own schedule.
    stale = [
        row
        for row in _actions(scenario)
        if row[1] in (scenario.anchor + timedelta(days=d) for d in (14, 21, 30, 45))
    ]
    assert stale and all(row[2] == "cancelled" for row in stale)

    fresh_first = [row for row in _actions(scenario) if row[1] == resend_at]
    assert fresh_first and fresh_first[0][0] == "first" and fresh_first[0][2] == "executed"
    fresh_future = [
        row
        for row in _actions(scenario)
        if row[1] in (resend_at + timedelta(days=d) for d in (7, 14, 21, 30, 45))
    ]
    assert len(fresh_future) == 5
    assert all(row[2] == "scheduled" for row in fresh_future)
    assert _jobs(scenario) == [("diagnose_case", {"case_id": str(scenario.case_id)})]


def test_day_45_escalates_instead_of_drafting(scenario: Scenario) -> None:
    _run(scenario, scenario.anchor + timedelta(days=45))

    assert _state(scenario) == "HUMAN_REVIEW"
    assert _jobs(scenario) == []
    human_review = [row for row in _actions(scenario) if row[0] == "human_review"]
    assert len(human_review) == 1
    assert human_review[0][2] == "executed"


def test_custom_tenant_cadence_replaces_default(scenario: Scenario) -> None:
    custom = [
        {"day": 0, "step": "manager_flag"},
        {"day": 3, "step": "followup"},
    ]
    with admin_connection() as conn:
        conn.execute(
            "update tenants set settings = %s where id = %s",
            (Jsonb({"cadence": custom}), scenario.tenant_id),
        )

    _run(scenario, scenario.anchor)

    assert _state(scenario) == "CONTACTED"
    actions = _actions(scenario)
    assert [(row[0], row[2]) for row in actions] == [
        ("manager_flag", "executed"),
        ("followup", "scheduled"),
    ]
    with admin_connection() as conn:
        flagged = conn.execute(
            "select flagged_manager_at from collection_cases where id = %s",
            (scenario.case_id,),
        ).fetchone()
    assert flagged is not None and flagged[0] is not None

    _run(scenario, scenario.anchor + timedelta(days=3))

    assert _state(scenario) == "DIAGNOSING"
    assert _jobs(scenario) == [("diagnose_case", {"case_id": str(scenario.case_id)})]
    assert [row[0] for row in _actions(scenario)] == ["manager_flag", "followup"]
