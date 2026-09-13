"""Tenant-configurable collection cadence scheduling (#28).

The scheduler only owns the decision to start the next cadence step. Email
steps are handed to the existing diagnose -> draft -> approval path; this
module never sends customer mail itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from ..audit import audit
from ..notifications import notify
from ..queue import Job, enqueue
from .state import SYSTEM, Event, transition

DEFAULT_CADENCE: list[dict[str, object]] = [
    {"day": 0, "step": "first"},
    {"day": 7, "step": "followup"},
    {"day": 14, "step": "firmer"},
    {"day": 21, "step": "escalation_contact"},
    {"day": 30, "step": "manager_flag"},
    {"day": 45, "step": "human_review"},
]
_VALID_STEPS = frozenset(item["step"] for item in DEFAULT_CADENCE)
_EMAIL_STEPS = frozenset({"first", "followup", "firmer", "escalation_contact"})


@dataclass(frozen=True)
class CadenceStep:
    day: int
    step: str


# Tests replace this value to exercise each boundary deterministically. Keeping
# the clock in one function also makes all scheduler timestamps UTC-aware.
_now: datetime | None = None


def now() -> datetime:
    return _now if _now is not None else datetime.now(UTC)


def _default_steps() -> tuple[CadenceStep, ...]:
    return tuple(CadenceStep(int(item["day"]), str(item["step"])) for item in DEFAULT_CADENCE)


def _cadence_steps(conn: psycopg.Connection[Any], tenant_id: UUID) -> tuple[CadenceStep, ...]:
    """Read a tenant cadence, falling back as one unit when validation fails."""

    row = conn.execute("select settings from tenants where id = %s", (tenant_id,)).fetchone()
    settings = row[0] if row is not None and isinstance(row[0], Mapping) else {}
    raw = settings.get("cadence")
    if not isinstance(raw, list):
        return _default_steps()

    steps: list[CadenceStep] = []
    seen_days: set[int] = set()
    seen_steps: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            return _default_steps()
        day = item.get("day")
        step = item.get("step")
        if (
            not isinstance(day, int)
            or isinstance(day, bool)
            or day < 0
            or not isinstance(step, str)
            or step not in _VALID_STEPS
            or day in seen_days
            or step in seen_steps
        ):
            return _default_steps()
        seen_days.add(day)
        seen_steps.add(step)
        steps.append(CadenceStep(day, step))
    return tuple(sorted(steps, key=lambda value: value.day))


def _last_outbound_send(
    conn: psycopg.Connection[Any], tenant_id: UUID, case_id: UUID
) -> tuple[UUID, datetime] | None:
    """Return the latest real send, with communication time as legacy fallback."""

    audit_row = conn.execute(
        """
        select c.id, a.at
        from audit_log a
        join communications c
          on c.id = a.entity_id and c.tenant_id = a.tenant_id
        where a.tenant_id = %s and a.entity_type = 'communication'
          and a.action = 'email_sent' and c.case_id = %s
          and c.direction = 'outbound'
        order by a.at desc, a.id desc
        limit 1
        """,
        (tenant_id, case_id),
    ).fetchone()
    if audit_row is not None:
        audit_communication_id, audit_at = audit_row
        assert isinstance(audit_communication_id, UUID)
        assert isinstance(audit_at, datetime)
        return audit_communication_id, audit_at

    communication_row = conn.execute(
        """
        select id, occurred_at
        from communications
        where tenant_id = %s and case_id = %s and direction = 'outbound'
          and sent_body is not null
        order by occurred_at desc, id desc
        limit 1
        """,
        (tenant_id, case_id),
    ).fetchone()
    if communication_row is None:
        return None
    communication_id, occurred_at = communication_row
    assert isinstance(communication_id, UUID)
    assert isinstance(occurred_at, datetime)
    return communication_id, occurred_at


def _has_inbound_reply(
    conn: psycopg.Connection[Any], tenant_id: UUID, case_id: UUID, sent_at: datetime
) -> bool:
    row = conn.execute(
        """
        select 1
        from communications
        where tenant_id = %s and case_id = %s and direction = 'inbound'
          and occurred_at > %s
        limit 1
        """,
        (tenant_id, case_id, sent_at),
    ).fetchone()
    return row is not None


def _is_new_anchor(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    case_id: UUID,
    sent_at: datetime,
    steps: tuple[CadenceStep, ...],
) -> bool:
    """Detect a send this case's schedule has never been materialized for."""

    first_step = steps[0]
    row = conn.execute(
        """
        select 1
        from collection_actions
        where tenant_id = %s and case_id = %s and action_type = %s and scheduled_for = %s
        limit 1
        """,
        (tenant_id, case_id, first_step.step, sent_at + timedelta(days=first_step.day)),
    ).fetchone()
    return row is None


def _supersede_prior_anchor(conn: psycopg.Connection[Any], tenant_id: UUID, case_id: UUID) -> None:
    """Cancel any still-open rows from a send this case has moved past.

    Each email step re-anchors the schedule to whatever time the resulting
    draft is actually approved and sent — which can land well after this
    case's earlier, unfired day-N boundaries. Without this, a stale boundary
    from a superseded cycle could become due at the same time as (or before)
    the new cycle's own schedule and fire out of order.
    """

    conn.execute(
        """
        update collection_actions
        set status = 'cancelled'
        where tenant_id = %s and case_id = %s and status in ('scheduled', 'suspended')
        """,
        (tenant_id, case_id),
    )


def _ensure_actions(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    case_id: UUID,
    sent_at: datetime,
    communication_id: UUID,
    steps: tuple[CadenceStep, ...],
) -> None:
    """Materialize the configured schedule once per send anchor."""

    if _is_new_anchor(conn, tenant_id, case_id, sent_at, steps):
        _supersede_prior_anchor(conn, tenant_id, case_id)

    for cadence_step in steps:
        scheduled_for = sent_at + timedelta(days=cadence_step.day)
        row = conn.execute(
            """
            select id, status
            from collection_actions
            where tenant_id = %s and case_id = %s and action_type = %s
              and scheduled_for = %s
            for update
            limit 1
            """,
            (tenant_id, case_id, cadence_step.step, scheduled_for),
        ).fetchone()
        if row is not None:
            if cadence_step.step == "first" and cadence_step.day == 0 and row[1] == "scheduled":
                conn.execute(
                    """
                    update collection_actions
                    set communication_id = %s, status = 'executed', executed_at = %s
                    where id = %s and tenant_id = %s and status = 'scheduled'
                    """,
                    (communication_id, sent_at, row[0], tenant_id),
                )
            continue

        initial = cadence_step.day == 0 and cadence_step.step == "first"
        conn.execute(
            """
            insert into collection_actions
              (tenant_id, case_id, action_type, communication_id, scheduled_for,
               executed_at, status)
            values (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                tenant_id,
                case_id,
                cadence_step.step,
                communication_id if initial else None,
                scheduled_for,
                sent_at if initial else None,
                "executed" if initial else "scheduled",
            ),
        )


def _mark_executed(
    conn: psycopg.Connection[Any], tenant_id: UUID, action_id: UUID, executed_at: datetime
) -> bool:
    updated = conn.execute(
        """
        update collection_actions
        set status = 'executed', executed_at = %s
        where id = %s and tenant_id = %s and status = 'scheduled'
        """,
        (executed_at, action_id, tenant_id),
    )
    return updated.rowcount == 1


def _rearm_future_actions(
    conn: psycopg.Connection[Any], tenant_id: UUID, case_id: UUID, resumed_at: datetime
) -> None:
    """Resume only boundaries that have not passed while the case was suspended."""

    conn.execute(
        """
        update collection_actions
        set status = 'scheduled'
        where tenant_id = %s and case_id = %s and status = 'suspended'
          and scheduled_for >= %s
        """,
        (tenant_id, case_id, resumed_at),
    )


def _suspend_pending_actions(conn: psycopg.Connection[Any], tenant_id: UUID, case_id: UUID) -> None:
    conn.execute(
        """
        update collection_actions
        set status = 'suspended'
        where tenant_id = %s and case_id = %s and status = 'scheduled'
        """,
        (tenant_id, case_id),
    )


def _execute_step(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    case_id: UUID,
    action_id: UUID,
    step: str,
    executed_at: datetime,
) -> None:
    if not _mark_executed(conn, tenant_id, action_id, executed_at):
        return

    if step in _EMAIL_STEPS:
        # diagnose_case is the existing entry point that queues draft_email;
        # retaining that handoff preserves grounding and human approval.
        transition(conn, case_id, Event.RETRY, actor=SYSTEM)
        enqueue(conn, "diagnose_case", {"case_id": str(case_id)}, tenant_id)
        return

    if step == "manager_flag":
        conn.execute(
            """
            update collection_cases
            set flagged_manager_at = %s
            where tenant_id = %s and id = %s
            """,
            (executed_at, tenant_id, case_id),
        )
        audit(
            conn,
            "system",
            None,
            "manager_flagged",
            "collection_case",
            case_id,
            after={"flagged_manager_at": executed_at.isoformat()},
        )
        notify(
            conn,
            tenant_id,
            "manager_flag",
            {"case_id": str(case_id), "flagged_manager_at": executed_at.isoformat()},
            case_id=case_id,
        )
        return

    if step == "human_review":
        _suspend_pending_actions(conn, tenant_id, case_id)
        transition(conn, case_id, Event.ESCALATE, actor=SYSTEM)
        return

    raise LookupError(f"unknown cadence step {step!r}")


def _run_case(
    conn: psycopg.Connection[Any], tenant_id: UUID, case_id: UUID, steps: tuple[CadenceStep, ...]
) -> None:
    row = conn.execute(
        """
        select state
        from collection_cases
        where tenant_id = %s and id = %s
        for update
        """,
        (tenant_id, case_id),
    ).fetchone()
    if row is None or row[0] != "CONTACTED":
        return

    outbound = _last_outbound_send(conn, tenant_id, case_id)
    if outbound is None:
        return
    communication_id, sent_at = outbound
    if _has_inbound_reply(conn, tenant_id, case_id, sent_at):
        return

    _ensure_actions(conn, tenant_id, case_id, sent_at, communication_id, steps)
    current = now()
    _rearm_future_actions(conn, tenant_id, case_id, current)
    due = conn.execute(
        """
        select id, action_type
        from collection_actions
        where tenant_id = %s and case_id = %s and status = 'scheduled'
          and scheduled_for <= %s
        order by scheduled_for desc, id desc
        limit 1
        """,
        (tenant_id, case_id, current),
    ).fetchone()
    if due is None:
        return
    action_id, step = due
    assert isinstance(action_id, UUID)
    assert isinstance(step, str)
    _execute_step(conn, tenant_id, case_id, action_id, step, current)


def run_cadence(conn: psycopg.Connection[Any], job: Job) -> None:
    """Run at most one due cadence boundary per CONTACTED case."""

    tenant_id = job.tenant_id
    steps = _cadence_steps(conn, tenant_id)
    rows = conn.execute(
        """
        select id
        from collection_cases
        where tenant_id = %s and state = 'CONTACTED'
        order by id
        """,
        (tenant_id,),
    ).fetchall()
    for (case_id,) in rows:
        assert isinstance(case_id, UUID)
        _run_case(conn, tenant_id, case_id, steps)
