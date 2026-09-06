"""Validate and store customer payment promises (#56, part 1 of #27)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.engine import promises
from app.engine.promises import (
    REASON_AMOUNT_EXCEEDS_BALANCE,
    REASON_DATE_TOO_FAR_OUT,
    REASON_NON_POSITIVE_AMOUNT,
    REASON_PAST_DATE,
    REASON_UNPARSEABLE_DATE,
    record_promise,
)
from app.engine.state import SYSTEM, Event, transition
from app.migrate import run
from app.queue import Job
from app.tenancy import admin_connection, tenant_connection

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")

TODAY = date(2026, 1, 1)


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
            (tenant_id, "Record Promise Test", Jsonb({})),
        )
        conn.execute(
            "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
            " values (%s, %s, %s, %s, now())",
            (customer_id, tenant_id, f"rp-{customer_id}", "Acme"),
        )
        conn.execute(
            """
            insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                  balance_cents, issued_date, due_date, status, synced_at)
            values (%s, %s, %s, %s, 'INV-56', %s, %s, %s, %s, 'Open', now())
            """,
            (
                invoice_id,
                tenant_id,
                customer_id,
                f"rp-{invoice_id}",
                BALANCE_CENTS,
                BALANCE_CENTS,
                date(2026, 7, 1),
                date(2026, 8, 1),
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


def _job(
    s: Scenario,
    communication_id: UUID,
    promised_date: str | None,
    promised_amount_cents: int | None | object = ...,
) -> Job:
    payload: dict[str, object] = {
        "case_id": str(s.case_id),
        "communication_id": str(communication_id),
    }
    if promised_date is not None:
        payload["promised_date"] = promised_date
    if promised_amount_cents is not ...:
        payload["promised_amount_cents"] = promised_amount_cents
    return Job(
        id=uuid4(),
        tenant_id=s.tenant_id,
        kind="record_promise",
        payload=payload,
        run_at=datetime.now(UTC),
        claimed_at=None,
        finished_at=None,
        attempts=1,
        last_error=None,
        status="running",
    )


def _run(s: Scenario, job: Job) -> None:
    with tenant_connection(s.tenant_id) as conn:
        record_promise(conn, job)


def _state(s: Scenario) -> str:
    with admin_connection() as conn:
        row = conn.execute(
            "select state from collection_cases where id = %s", (s.case_id,)
        ).fetchone()
    assert row is not None
    return row[0]


def _promise(s: Scenario, communication_id: UUID) -> tuple[str, int, date]:
    with admin_connection() as conn:
        row = conn.execute(
            """
            select status, amount_cents, promised_date
            from promises_to_pay
            where tenant_id = %s and source_communication_id = %s
            """,
            (s.tenant_id, communication_id),
        ).fetchone()
    assert row is not None
    return row


def _rejection_reason(s: Scenario) -> str:
    with admin_connection() as conn:
        rows = conn.execute(
            """
            select after from audit_log
            where tenant_id = %s and action = 'promise_rejected'
            order by id
            """,
            (s.tenant_id,),
        ).fetchall()
    assert len(rows) == 1
    return rows[0][0]["reason"]


def test_valid_promise_is_stored_and_case_moves_to_promise_to_pay(scenario: Scenario) -> None:
    communication_id = _communication(scenario)
    _run(scenario, _job(scenario, communication_id, "2026-01-15", 20_000))

    assert _state(scenario) == "PROMISE_TO_PAY"
    status, amount_cents, promised_date = _promise(scenario, communication_id)
    assert status == "open"
    assert amount_cents == 20_000
    assert promised_date == date(2026, 1, 15)


def test_missing_amount_defaults_to_the_full_balance(scenario: Scenario) -> None:
    communication_id = _communication(scenario)
    _run(scenario, _job(scenario, communication_id, "2026-01-15"))

    assert _state(scenario) == "PROMISE_TO_PAY"
    _, amount_cents, _ = _promise(scenario, communication_id)
    assert amount_cents == scenario.balance_cents


def test_past_date_escalates_with_a_distinct_reason(scenario: Scenario) -> None:
    communication_id = _communication(scenario)
    _run(scenario, _job(scenario, communication_id, "2025-12-31", 20_000))

    assert _state(scenario) == "HUMAN_REVIEW"
    assert _rejection_reason(scenario) == REASON_PAST_DATE


def test_unparseable_date_escalates_with_a_distinct_reason(scenario: Scenario) -> None:
    communication_id = _communication(scenario)
    _run(scenario, _job(scenario, communication_id, "not a date", 20_000))

    assert _state(scenario) == "HUMAN_REVIEW"
    assert _rejection_reason(scenario) == REASON_UNPARSEABLE_DATE


def test_date_beyond_max_promise_days_escalates_with_a_distinct_reason(
    scenario: Scenario,
) -> None:
    too_far = (TODAY + timedelta(days=61)).isoformat()
    communication_id = _communication(scenario)
    _run(scenario, _job(scenario, communication_id, too_far, 20_000))

    assert _state(scenario) == "HUMAN_REVIEW"
    assert _rejection_reason(scenario) == REASON_DATE_TOO_FAR_OUT


def test_zero_amount_escalates_with_a_distinct_reason(scenario: Scenario) -> None:
    communication_id = _communication(scenario)
    _run(scenario, _job(scenario, communication_id, "2026-01-15", 0))

    assert _state(scenario) == "HUMAN_REVIEW"
    assert _rejection_reason(scenario) == REASON_NON_POSITIVE_AMOUNT


def test_negative_amount_escalates_with_a_distinct_reason(scenario: Scenario) -> None:
    communication_id = _communication(scenario)
    _run(scenario, _job(scenario, communication_id, "2026-01-15", -500))

    assert _state(scenario) == "HUMAN_REVIEW"
    assert _rejection_reason(scenario) == REASON_NON_POSITIVE_AMOUNT


def test_amount_exceeding_balance_escalates_with_a_distinct_reason(scenario: Scenario) -> None:
    communication_id = _communication(scenario)
    _run(
        scenario,
        _job(scenario, communication_id, "2026-01-15", scenario.balance_cents + 1),
    )

    assert _state(scenario) == "HUMAN_REVIEW"
    assert _rejection_reason(scenario) == REASON_AMOUNT_EXCEEDS_BALANCE


def test_all_invalid_reasons_are_distinct() -> None:
    reasons = {
        REASON_UNPARSEABLE_DATE,
        REASON_PAST_DATE,
        REASON_DATE_TOO_FAR_OUT,
        REASON_NON_POSITIVE_AMOUNT,
        REASON_AMOUNT_EXCEEDS_BALANCE,
    }
    assert len(reasons) == 5


def test_second_promise_supersedes_the_first(scenario: Scenario) -> None:
    first_communication = _communication(scenario)
    _run(scenario, _job(scenario, first_communication, "2026-01-15", 10_000))
    assert _state(scenario) == "PROMISE_TO_PAY"

    second_communication = _communication(scenario)
    _run(scenario, _job(scenario, second_communication, "2026-02-01", 15_000))

    assert _state(scenario) == "PROMISE_TO_PAY"
    first_status, _, _ = _promise(scenario, first_communication)
    second_status, second_amount, second_date = _promise(scenario, second_communication)
    assert first_status == "superseded"
    assert second_status == "open"
    assert second_amount == 15_000
    assert second_date == date(2026, 2, 1)


def test_record_promise_is_registered_with_the_worker() -> None:
    from app.worker import HANDLERS

    assert HANDLERS["record_promise"] is record_promise
