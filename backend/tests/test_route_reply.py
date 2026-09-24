"""Deterministic routing for classified replies (#55), table-transcribed."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.engine.route_reply import route_reply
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


@dataclass(frozen=True)
class Scenario:
    tenant_id: UUID
    customer_id: UUID
    case_id: UUID
    communication_id: UUID
    next_touch: datetime


@dataclass(frozen=True)
class RoutingRow:
    label: str
    state: str
    job_kind: str | None = None
    note: bool = False
    alternate_contact: bool = False
    schedule_delta: timedelta | None = None
    return_date: date | None = None


# Issue #55's table, one row per label. Branch-specific and fail-closed cases
# below keep this transcription readable instead of hiding policy in test code.
ROUTING_SPEC = (
    RoutingRow("PAYMENT_CONFIRMED", "CONTACTED", note=True),
    RoutingRow("PAYMENT_SCHEDULED", "CONTACTED", "record_promise"),
    RoutingRow("REQUEST_FOR_DOCUMENT", "DIAGNOSING", "diagnose_case"),
    RoutingRow("DISPUTE", "CONTACTED", "flag_dispute"),
    RoutingRow("WRONG_CONTACT", "DIAGNOSING", "draft_email", note=True, alternate_contact=True),
    RoutingRow("NEEDS_APPROVAL", "CONTACTED", note=True, schedule_delta=timedelta(days=3)),
    RoutingRow("REFUSAL_TO_PAY", "HUMAN_REVIEW"),
    RoutingRow("PAYMENT_PROBLEM", "HUMAN_REVIEW", note=True),
    RoutingRow("GENERAL_QUERY", "DIAGNOSING", "diagnose_case"),
    RoutingRow("OUT_OF_OFFICE", "CONTACTED", return_date=date(2035, 1, 15)),
    RoutingRow("UNKNOWN", "HUMAN_REVIEW"),
)


@pytest.fixture
def scenario() -> Iterator[Scenario]:
    run(DATABASE_URL)
    tenant_id, customer_id, invoice_id, case_id, communication_id = (
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    next_touch = datetime(2035, 1, 5, 12, tzinfo=UTC)
    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, name, settings) values (%s, %s, %s)",
            (
                tenant_id,
                "Route Reply Test",
                Jsonb({"approval_wait_days": 3}),
            ),
        )
        conn.execute(
            "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
            " values (%s, %s, %s, %s, now())",
            (customer_id, tenant_id, f"route-{customer_id}", "Acme"),
        )
        conn.execute(
            """
            insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                  balance_cents, issued_date, due_date, status, synced_at)
            values (%s, %s, %s, %s, 'INV-55', 12345, 12345, %s, %s, 'Open', now())
            """,
            (
                invoice_id,
                tenant_id,
                customer_id,
                f"route-{invoice_id}",
                date(2026, 7, 1),
                date(2026, 8, 1),
            ),
        )
        conn.execute(
            "insert into collection_cases (id, tenant_id, invoice_id, blocker_type)"
            " values (%s, %s, %s, 'forgetfulness')",
            (case_id, tenant_id, invoice_id),
        )
        conn.execute(
            """
            insert into communications (id, tenant_id, case_id, direction, sent_body)
            values (%s, %s, %s, 'inbound', 'A stored, already-classified reply')
            """,
            (communication_id, tenant_id, case_id),
        )
        conn.execute(
            """
            insert into collection_actions (tenant_id, case_id, action_type, scheduled_for)
            values (%s, %s, 'followup', %s)
            """,
            (tenant_id, case_id, next_touch),
        )

    with tenant_connection(tenant_id) as conn:
        transition(conn, case_id, Event.DIAGNOSED, actor=SYSTEM)
        transition(conn, case_id, Event.DRAFT_READY, actor=SYSTEM)
        transition(conn, case_id, Event.SENT, actor=SYSTEM)

    yield Scenario(tenant_id, customer_id, case_id, communication_id, next_touch)

    with admin_connection() as conn:
        conn.execute("delete from jobs where tenant_id = %s", (tenant_id,))
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        for table in (
            "collection_actions",
            "communications",
            "collection_cases",
            "invoices",
            "contacts",
            "customers",
        ):
            conn.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


def _job(s: Scenario, label: str, extracted: dict[str, object] | None = None) -> Job:
    return Job(
        id=uuid4(),
        tenant_id=s.tenant_id,
        kind="route_reply",
        payload={
            "communication_id": str(s.communication_id),
            "label": label,
            "confidence": 0.9,
            "extracted": extracted or {},
        },
        run_at=datetime.now(UTC),
        claimed_at=None,
        finished_at=None,
        attempts=1,
        last_error=None,
        status="running",
    )


def _run(s: Scenario, label: str, extracted: dict[str, object] | None = None) -> None:
    with tenant_connection(s.tenant_id) as conn:
        route_reply(conn, _job(s, label, extracted))


def _state(s: Scenario) -> str:
    with admin_connection() as conn:
        row = conn.execute(
            "select state from collection_cases where id = %s", (s.case_id,)
        ).fetchone()
    assert row is not None
    return row[0]


def _jobs(s: Scenario) -> list[tuple[str, dict[str, object]]]:
    with admin_connection() as conn:
        return conn.execute(
            "select kind, payload from jobs where tenant_id = %s order by run_at, id",
            (s.tenant_id,),
        ).fetchall()


def _evidence(s: Scenario) -> list[dict[str, object]]:
    with admin_connection() as conn:
        row = conn.execute(
            "select evidence from collection_cases where id = %s", (s.case_id,)
        ).fetchone()
    assert row is not None
    return row[0]


def _next_touch(s: Scenario) -> datetime:
    with admin_connection() as conn:
        row = conn.execute(
            """
            select scheduled_for from collection_actions
            where tenant_id = %s and case_id = %s and status = 'scheduled'
            order by scheduled_for, id limit 1
            """,
            (s.tenant_id, s.case_id),
        ).fetchone()
    assert row is not None
    return row[0]


def _routing_audit(s: Scenario) -> dict[str, object]:
    with admin_connection() as conn:
        rows = conn.execute(
            """
            select after from audit_log
            where tenant_id = %s and action = 'reply_routed'
            order by id
            """,
            (s.tenant_id,),
        ).fetchall()
    assert len(rows) == 1
    return rows[0][0]


def _blocker_diagnosis(s: Scenario) -> tuple[str | None, float | None, list[dict[str, object]]]:
    with admin_connection() as conn:
        row = conn.execute(
            """
            select blocker_type, blocker_confidence, evidence
            from collection_cases
            where id = %s and tenant_id = %s
            """,
            (s.case_id, s.tenant_id),
        ).fetchone()
    assert row is not None
    return row


def _case_diagnosis_audit(s: Scenario) -> dict[str, object]:
    with admin_connection() as conn:
        rows = conn.execute(
            """
            select actor_type, action, entity_type, entity_id, after
            from audit_log
            where tenant_id = %s and action = 'case_diagnosed'
              and entity_type = 'collection_case' and entity_id = %s
            order by id
            """,
            (s.tenant_id, s.case_id),
        ).fetchall()
    assert len(rows) == 1
    actor_type, action, entity_type, entity_id, after = rows[0]
    return {
        "actor_type": actor_type,
        "action": action,
        "entity_type": entity_type,
        "entity_id": str(entity_id),
        "after": after,
    }


def _reply_diagnosis(blocker_type: str, scenario: Scenario, label: str) -> dict[str, object]:
    return {
        "blocker_type": blocker_type,
        "blocker_confidence": 1.0,
        "evidence": [
            {
                "entity": "communication",
                "id": str(scenario.communication_id),
                "field": "classification",
                "note": f"reply classified {label}",
            }
        ],
        "method": "reply_label",
    }


@pytest.mark.parametrize("row", ROUTING_SPEC, ids=lambda row: row.label.lower())
def test_every_label_routes_per_the_table(scenario: Scenario, row: RoutingRow) -> None:
    if row.alternate_contact:
        with admin_connection() as conn:
            conn.execute(
                """
                insert into contacts (tenant_id, customer_id, email, is_billing)
                values (%s, %s, 'alternate@acme.example', true)
                """,
                (scenario.tenant_id, scenario.customer_id),
            )

    extracted: dict[str, object] = {}
    if row.label == "PAYMENT_SCHEDULED":
        extracted = {"promised_date": "not-validated-here", "promised_amount_cents": -17}
    elif row.return_date is not None:
        extracted = {"return_date": row.return_date.isoformat()}

    _run(scenario, row.label, extracted)

    assert _state(scenario) == row.state
    jobs = _jobs(scenario)
    if row.job_kind == "record_promise":
        assert jobs == [
            (
                "record_promise",
                {
                    "case_id": str(scenario.case_id),
                    "communication_id": str(scenario.communication_id),
                    **extracted,
                },
            )
        ]
    elif row.job_kind == "diagnose_case":
        assert jobs == [
            (
                "diagnose_case",
                {"case_id": str(scenario.case_id)},
            )
        ]
    elif row.job_kind == "flag_dispute":
        assert jobs == [
            (
                "flag_dispute",
                {
                    "case_id": str(scenario.case_id),
                    "communication_id": str(scenario.communication_id),
                },
            )
        ]
    elif row.job_kind == "draft_email":
        assert jobs == [
            (
                "draft_email",
                {
                    "case_id": str(scenario.case_id),
                    "communication_id": str(scenario.communication_id),
                },
            )
        ]
    else:
        assert jobs == []

    evidence = _evidence(scenario)
    if row.note:
        assert evidence[-1]["entity"] == "communication"
        assert evidence[-1]["id"] == str(scenario.communication_id)
        assert evidence[-1]["field"] == "classification"
        assert evidence[-1]["note"]
    else:
        assert evidence == []

    if row.schedule_delta is not None:
        assert _next_touch(scenario) == scenario.next_touch + row.schedule_delta
    elif row.return_date is not None:
        assert _next_touch(scenario) == datetime.combine(
            row.return_date + timedelta(days=1), time.min, UTC
        )
    else:
        assert _next_touch(scenario) == scenario.next_touch

    audit = _routing_audit(scenario)
    assert audit["case_id"] == str(scenario.case_id)
    assert audit["label"] == row.label
    assert audit["confidence"] == pytest.approx(0.9)
    assert audit["action"]


def test_wrong_contact_without_an_alternate_escalates(scenario: Scenario) -> None:
    _run(scenario, "WRONG_CONTACT")

    assert _state(scenario) == "HUMAN_REVIEW"
    assert _jobs(scenario) == []
    assert _evidence(scenario) == []
    assert _routing_audit(scenario)["action"] == "escalate_no_alternate_contact"


def test_out_of_office_with_unparseable_date_pushes_next_touch_seven_days(
    scenario: Scenario,
) -> None:
    _run(scenario, "OUT_OF_OFFICE", {"return_date": "sometime after the holidays"})

    assert _state(scenario) == "CONTACTED"
    assert _next_touch(scenario) == scenario.next_touch + timedelta(days=7)
    assert _routing_audit(scenario)["action"] == "defer_out_of_office"


def test_default_confidence_floor_overrides_a_non_escalating_label(scenario: Scenario) -> None:
    job = _job(scenario, "PAYMENT_SCHEDULED", {"promised_date": "2035-01-20"})
    job = replace(job, payload={**job.payload, "confidence": 0.74})

    with tenant_connection(scenario.tenant_id) as conn:
        route_reply(conn, job)

    assert _state(scenario) == "HUMAN_REVIEW"
    assert _jobs(scenario) == []
    audit = _routing_audit(scenario)
    assert audit["action"] == "escalate_low_confidence"
    assert audit["confidence_floor"] == pytest.approx(0.75)


def test_default_approval_wait_is_seven_days(scenario: Scenario) -> None:
    with admin_connection() as conn:
        conn.execute(
            "update tenants set settings = '{}' where id = %s",
            (scenario.tenant_id,),
        )

    _run(scenario, "NEEDS_APPROVAL")

    assert _next_touch(scenario) == scenario.next_touch + timedelta(days=7)


def test_needs_approval_defers_and_records_approval_stuck(scenario: Scenario) -> None:
    _run(scenario, "NEEDS_APPROVAL")

    assert _state(scenario) == "CONTACTED"
    assert _next_touch(scenario) == scenario.next_touch + timedelta(days=3)
    assert _jobs(scenario) == []
    expected = _reply_diagnosis("approval_stuck", scenario, "NEEDS_APPROVAL")
    assert _blocker_diagnosis(scenario) == (
        "approval_stuck",
        1.0,
        expected["evidence"],
    )
    assert _case_diagnosis_audit(scenario) == {
        "actor_type": "system",
        "action": "case_diagnosed",
        "entity_type": "collection_case",
        "entity_id": str(scenario.case_id),
        "after": expected,
    }


def test_tenant_confidence_floor_is_respected(scenario: Scenario) -> None:
    with admin_connection() as conn:
        conn.execute(
            "update tenants set settings = settings || %s where id = %s",
            (Jsonb({"classify_confidence_floor": 0.95}), scenario.tenant_id),
        )

    _run(scenario, "PAYMENT_CONFIRMED")

    assert _state(scenario) == "HUMAN_REVIEW"
    assert _evidence(scenario) == []
    assert _routing_audit(scenario)["confidence_floor"] == pytest.approx(0.95)


def test_payment_problem_escalates_and_records_cashflow(scenario: Scenario) -> None:
    _run(scenario, "PAYMENT_PROBLEM")

    assert _state(scenario) == "HUMAN_REVIEW"
    assert _next_touch(scenario) == scenario.next_touch
    assert _jobs(scenario) == []
    expected = _reply_diagnosis("cashflow", scenario, "PAYMENT_PROBLEM")
    assert _blocker_diagnosis(scenario) == ("cashflow", 1.0, expected["evidence"])
    assert _case_diagnosis_audit(scenario) == {
        "actor_type": "system",
        "action": "case_diagnosed",
        "entity_type": "collection_case",
        "entity_id": str(scenario.case_id),
        "after": expected,
    }


def test_unknown_label_string_escalates(scenario: Scenario) -> None:
    _run(scenario, "MODEL_INVENTED_THIS")

    assert _state(scenario) == "HUMAN_REVIEW"
    assert _jobs(scenario) == []
    assert _routing_audit(scenario)["action"] == "escalate_unknown_label"


def test_only_the_earliest_scheduled_touch_is_pushed(scenario: Scenario) -> None:
    later_touch = scenario.next_touch + timedelta(days=20)
    with admin_connection() as conn:
        conn.execute(
            """
            insert into collection_actions (tenant_id, case_id, action_type, scheduled_for)
            values (%s, %s, 'firmer_followup', %s)
            """,
            (scenario.tenant_id, scenario.case_id, later_touch),
        )

    _run(scenario, "NEEDS_APPROVAL")

    with admin_connection() as conn:
        rows = conn.execute(
            """
            select action_type, scheduled_for from collection_actions
            where tenant_id = %s and case_id = %s order by scheduled_for
            """,
            (scenario.tenant_id, scenario.case_id),
        ).fetchall()
    assert rows == [
        ("followup", scenario.next_touch + timedelta(days=3)),
        ("firmer_followup", later_touch),
    ]


def test_route_reply_is_registered_with_the_worker() -> None:
    from app.worker import HANDLERS

    assert HANDLERS["route_reply"] is route_reply
