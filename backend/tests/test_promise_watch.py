"""Promise watcher + break-count ladder (#57, part 2 of #27).

Promise-date theater is a named product risk: a customer can promise a date
just to end the conversation, never intending to pay. `watch_promises` is the
daily check that catches that — a promise whose date has passed with the
invoice still owed is a broken promise, and repeated breaks on the same case
hand it to a human instead of retrying forever.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.engine import promises
from app.engine.promises import mark_promise_kept, watch_promises
from app.engine.state import SYSTEM, Event, transition
from app.migrate import run
from app.queue import Job
from app.tenancy import admin_connection, tenant_connection

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")

TODAY = date(2026, 3, 1)
PAST_DATE = date(2026, 2, 15)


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
class Scenario:
    tenant_id: UUID
    customer_id: UUID
    invoice_id: UUID
    case_id: UUID
    balance_cents: int


BALANCE_CENTS = 50_000


@pytest.fixture
def scenario(monkeypatch: pytest.MonkeyPatch) -> Iterator[Scenario]:
    monkeypatch.setattr(promises, "today", lambda: TODAY)

    run(DATABASE_URL)
    tenant_id, customer_id, invoice_id, case_id = uuid4(), uuid4(), uuid4(), uuid4()
    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, name, settings) values (%s, %s, %s)",
            (tenant_id, "Promise Watch Test", Jsonb({})),
        )
        conn.execute(
            "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
            " values (%s, %s, %s, %s, now())",
            (customer_id, tenant_id, f"pw-{customer_id}", "Acme"),
        )
        conn.execute(
            """
            insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                  balance_cents, issued_date, due_date, status, synced_at)
            values (%s, %s, %s, %s, 'INV-57', %s, %s, %s, %s, 'Open', now())
            """,
            (
                invoice_id,
                tenant_id,
                customer_id,
                f"pw-{invoice_id}",
                BALANCE_CENTS,
                BALANCE_CENTS,
                date(2026, 1, 1),
                date(2026, 2, 1),
            ),
        )
        conn.execute(
            "insert into collection_cases (id, tenant_id, invoice_id, blocker_type)"
            " values (%s, %s, %s, 'forgetfulness')",
            (case_id, tenant_id, invoice_id),
        )

    with tenant_connection(tenant_id) as conn:
        transition(conn, case_id, Event.DIAGNOSED, actor=SYSTEM)
        transition(conn, case_id, Event.DRAFT_READY, actor=SYSTEM)
        transition(conn, case_id, Event.SENT, actor=SYSTEM)
        transition(conn, case_id, Event.REPLY_PROMISE, actor=SYSTEM)

    yield Scenario(tenant_id, customer_id, invoice_id, case_id, BALANCE_CENTS)

    with admin_connection() as conn:
        conn.execute("delete from jobs where tenant_id = %s", (tenant_id,))
        conn.execute("delete from promises_to_pay where tenant_id = %s", (tenant_id,))
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        for table in ("communications", "collection_cases", "invoices", "customers"):
            conn.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


def _communication(s: Scenario) -> UUID:
    communication_id = uuid4()
    with admin_connection() as conn:
        conn.execute(
            """
            insert into communications (id, tenant_id, case_id, direction, sent_body)
            values (%s, %s, %s, 'inbound', 'promise reply')
            """,
            (communication_id, s.tenant_id, s.case_id),
        )
    return communication_id


def _insert_promise(s: Scenario, promised_date: date, amount_cents: int | None = None) -> UUID:
    communication_id = _communication(s)
    promise_id = uuid4()
    with admin_connection() as conn:
        conn.execute(
            """
            insert into promises_to_pay
              (id, tenant_id, case_id, amount_cents, promised_date, source_communication_id, status)
            values (%s, %s, %s, %s, %s, %s, 'open')
            """,
            (
                promise_id,
                s.tenant_id,
                s.case_id,
                amount_cents if amount_cents is not None else s.balance_cents,
                promised_date,
                communication_id,
            ),
        )
    return promise_id


def _job(s: Scenario) -> Job:
    return Job(
        id=uuid4(),
        tenant_id=s.tenant_id,
        kind="watch_promises",
        payload={},
        run_at=datetime.now(UTC),
        claimed_at=None,
        finished_at=None,
        attempts=1,
        last_error=None,
        status="running",
    )


def _watch(s: Scenario) -> None:
    with tenant_connection(s.tenant_id) as conn:
        watch_promises(conn, _job(s))


def _state(s: Scenario) -> str:
    with admin_connection() as conn:
        row = conn.execute(
            "select state from collection_cases where id = %s", (s.case_id,)
        ).fetchone()
    assert row is not None
    return row[0]


def _break_count(s: Scenario) -> int:
    with admin_connection() as conn:
        row = conn.execute(
            "select break_count from collection_cases where id = %s", (s.case_id,)
        ).fetchone()
    assert row is not None
    return row[0]


def _promise_status(promise_id: UUID) -> str:
    with admin_connection() as conn:
        row = conn.execute(
            "select status from promises_to_pay where id = %s", (promise_id,)
        ).fetchone()
    assert row is not None
    return row[0]


def _queued_jobs(s: Scenario, kind: str) -> list[UUID]:
    with admin_connection() as conn:
        rows = conn.execute(
            "select id from jobs where tenant_id = %s and kind = %s order by id",
            (s.tenant_id, kind),
        ).fetchall()
    return [row[0] for row in rows]


def _set_balance(s: Scenario, balance_cents: int) -> None:
    with admin_connection() as conn:
        conn.execute(
            "update invoices set balance_cents = %s where id = %s",
            (balance_cents, s.invoice_id),
        )


def test_first_break_retries_and_enqueues_diagnosis(scenario: Scenario) -> None:
    promise_id = _insert_promise(scenario, PAST_DATE)

    _watch(scenario)

    assert _promise_status(promise_id) == "broken"
    assert _break_count(scenario) == 1
    assert _state(scenario) == "DIAGNOSING"
    jobs = _queued_jobs(scenario, "diagnose_case")
    assert len(jobs) == 1


def test_rerun_same_day_does_not_double_break(scenario: Scenario) -> None:
    promise_id = _insert_promise(scenario, PAST_DATE)

    _watch(scenario)
    _watch(scenario)

    assert _promise_status(promise_id) == "broken"
    assert _break_count(scenario) == 1
    assert _state(scenario) == "DIAGNOSING"
    assert len(_queued_jobs(scenario, "diagnose_case")) == 1


def test_second_break_escalates_to_human_review(scenario: Scenario) -> None:
    _insert_promise(scenario, PAST_DATE)
    _watch(scenario)
    assert _state(scenario) == "DIAGNOSING"

    with tenant_connection(scenario.tenant_id) as conn:
        transition(conn, scenario.case_id, Event.DRAFT_READY, actor=SYSTEM)
        transition(conn, scenario.case_id, Event.SENT, actor=SYSTEM)
        transition(conn, scenario.case_id, Event.REPLY_PROMISE, actor=SYSTEM)
    second_promise_id = _insert_promise(scenario, PAST_DATE)

    _watch(scenario)

    assert _promise_status(second_promise_id) == "broken"
    assert _break_count(scenario) == 2
    assert _state(scenario) == "HUMAN_REVIEW"
    # No new diagnosis was queued for the escalated break.
    assert len(_queued_jobs(scenario, "diagnose_case")) == 1


def test_future_promise_is_left_alone(scenario: Scenario) -> None:
    future_date = date(2026, 3, 15)
    promise_id = _insert_promise(scenario, future_date)

    _watch(scenario)

    assert _promise_status(promise_id) == "open"
    assert _break_count(scenario) == 0
    assert _state(scenario) == "PROMISE_TO_PAY"


def test_promise_kept_marks_promise_without_touching_case_state(scenario: Scenario) -> None:
    promise_id = _insert_promise(scenario, PAST_DATE)
    _set_balance(scenario, 0)

    with tenant_connection(scenario.tenant_id) as conn:
        mark_promise_kept(conn, scenario.case_id)

    assert _promise_status(promise_id) == "kept"
    assert _state(scenario) == "PROMISE_TO_PAY"
