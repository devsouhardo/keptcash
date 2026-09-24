"""Route already-classified replies through the deterministic case policy table."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from ..audit import audit
from ..queue import Job, enqueue
from .state import SYSTEM, Event, transition

DEFAULT_CONFIDENCE_FLOOR = 0.75
DEFAULT_APPROVAL_WAIT_DAYS = 7
DEFAULT_OUT_OF_OFFICE_DAYS = 7


@dataclass(frozen=True)
class RouteContext:
    conn: psycopg.Connection[Any]
    tenant_id: UUID
    case_id: UUID
    communication_id: UUID
    customer_id: UUID
    extracted: dict[str, object]
    settings: dict[str, object]


Action = Callable[[RouteContext], str]


def _setting_days(settings: Mapping[str, object], key: str, default: int) -> int:
    value = settings.get(key, default)
    return (
        value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else default
    )


def _confidence_floor(settings: Mapping[str, object]) -> float:
    value = settings.get("classify_confidence_floor", DEFAULT_CONFIDENCE_FLOOR)
    try:
        floor = float(value)
    except (TypeError, ValueError):
        return DEFAULT_CONFIDENCE_FLOOR
    return floor if 0 <= floor <= 1 else DEFAULT_CONFIDENCE_FLOOR


def _append_note(context: RouteContext, note: str) -> None:
    evidence = {
        "entity": "communication",
        "id": str(context.communication_id),
        "field": "classification",
        "note": note,
    }
    context.conn.execute(
        """
        update collection_cases
        set evidence = evidence || %s
        where id = %s and tenant_id = %s
        """,
        (Jsonb([evidence]), context.case_id, context.tenant_id),
    )


def _next_touch(context: RouteContext) -> tuple[UUID, datetime] | None:
    row = context.conn.execute(
        """
        select id, scheduled_for
        from collection_actions
        where tenant_id = %s and case_id = %s and status = 'scheduled'
        order by scheduled_for, id
        for update
        limit 1
        """,
        (context.tenant_id, context.case_id),
    ).fetchone()
    if row is None:
        return None
    action_id, scheduled_for = row
    assert isinstance(action_id, UUID)
    assert isinstance(scheduled_for, datetime)
    return action_id, scheduled_for


def _set_next_touch(context: RouteContext, action_id: UUID, scheduled_for: datetime) -> None:
    context.conn.execute(
        """
        update collection_actions
        set scheduled_for = %s
        where id = %s and tenant_id = %s and status = 'scheduled'
        """,
        (scheduled_for, action_id, context.tenant_id),
    )


def _record_reply_diagnosis(context: RouteContext, blocker_type: str, note: str) -> None:
    evidence = [
        {
            "entity": "communication",
            "id": str(context.communication_id),
            "field": "classification",
            "note": note,
        }
    ]
    context.conn.execute(
        """
        update collection_cases
        set blocker_type = %s, blocker_confidence = %s, evidence = %s
        where id = %s and tenant_id = %s
        """,
        (blocker_type, 1.0, Jsonb(evidence), context.case_id, context.tenant_id),
    )
    audit(
        context.conn,
        "system",
        None,
        "case_diagnosed",
        "collection_case",
        context.case_id,
        after={
            "blocker_type": blocker_type,
            "blocker_confidence": 1.0,
            "evidence": evidence,
            "method": "reply_label",
        },
    )


def _note_payment(context: RouteContext) -> str:
    _append_note(context, "customer reports payment; awaiting ledger match")
    return "note_payment_confirmed"


def _record_promise(context: RouteContext) -> str:
    enqueue(
        context.conn,
        "record_promise",
        {
            "case_id": str(context.case_id),
            "communication_id": str(context.communication_id),
            **context.extracted,
        },
        context.tenant_id,
    )
    return "enqueue_record_promise"


def _diagnose_with_context(context: RouteContext) -> str:
    transition(context.conn, context.case_id, Event.RETRY, actor=SYSTEM)
    # Diagnosis reads the case-scoped email_body document, so the classifier's
    # communication id and extracted fields are not needed in this job.
    enqueue(
        context.conn,
        "diagnose_case",
        {"case_id": str(context.case_id)},
        context.tenant_id,
    )
    return "enqueue_diagnose_case"


def _flag_dispute(context: RouteContext) -> str:
    enqueue(
        context.conn,
        "flag_dispute",
        {
            "case_id": str(context.case_id),
            "communication_id": str(context.communication_id),
        },
        context.tenant_id,
    )
    return "enqueue_flag_dispute"


def _wrong_contact(context: RouteContext) -> str:
    alternate = context.conn.execute(
        """
        select 1
        from contacts
        where tenant_id = %s and customer_id = %s and is_billing and bounced_at is null
        order by id
        limit 1
        """,
        (context.tenant_id, context.customer_id),
    ).fetchone()
    if alternate is None:
        transition(context.conn, context.case_id, Event.ESCALATE, actor=SYSTEM)
        return "escalate_no_alternate_contact"

    _append_note(context, "customer reports wrong contact; alternate billing contact is synced")
    transition(context.conn, context.case_id, Event.RETRY, actor=SYSTEM)
    enqueue(
        context.conn,
        "draft_email",
        {
            "case_id": str(context.case_id),
            "communication_id": str(context.communication_id),
        },
        context.tenant_id,
    )
    return "enqueue_redraft_for_alternate_contact"


def _defer_approval(context: RouteContext) -> str:
    touch = _next_touch(context)
    if touch is not None:
        days = _setting_days(
            context.settings,
            "approval_wait_days",
            DEFAULT_APPROVAL_WAIT_DAYS,
        )
        _set_next_touch(context, touch[0], touch[1] + timedelta(days=days))
    _record_reply_diagnosis(
        context,
        "approval_stuck",
        "reply classified NEEDS_APPROVAL",
    )
    return "defer_for_customer_approval"


def _escalate(context: RouteContext) -> str:
    transition(context.conn, context.case_id, Event.ESCALATE, actor=SYSTEM)
    return "escalate"


def _payment_problem(context: RouteContext) -> str:
    _record_reply_diagnosis(
        context,
        "cashflow",
        "reply classified PAYMENT_PROBLEM",
    )
    return _escalate(context)


def _defer_out_of_office(context: RouteContext) -> str:
    touch = _next_touch(context)
    if touch is None:
        return "defer_out_of_office"

    raw_return_date = context.extracted.get("return_date")
    try:
        return_date = (
            date.fromisoformat(raw_return_date) if isinstance(raw_return_date, str) else None
        )
    except ValueError:
        return_date = None

    if return_date is None:
        scheduled_for = touch[1] + timedelta(days=DEFAULT_OUT_OF_OFFICE_DAYS)
    else:
        after_return = datetime.combine(return_date + timedelta(days=1), time.min, UTC)
        scheduled_for = max(touch[1], after_return)
    _set_next_touch(context, touch[0], scheduled_for)
    return "defer_out_of_office"


# The issue #55 routing table as executable data. Unknown strings deliberately
# do not enter this mapping; route_reply handles them with the same fail-closed
# transition as UNKNOWN while preserving the distinction in its audit record.
ACTIONS: dict[str, Action] = {
    "PAYMENT_CONFIRMED": _note_payment,
    "PAYMENT_SCHEDULED": _record_promise,
    "REQUEST_FOR_DOCUMENT": _diagnose_with_context,
    "DISPUTE": _flag_dispute,
    "WRONG_CONTACT": _wrong_contact,
    "NEEDS_APPROVAL": _defer_approval,
    "REFUSAL_TO_PAY": _escalate,
    "PAYMENT_PROBLEM": _payment_problem,
    "GENERAL_QUERY": _diagnose_with_context,
    "OUT_OF_OFFICE": _defer_out_of_office,
    "UNKNOWN": _escalate,
}


def _context(conn: psycopg.Connection[Any], job: Job) -> RouteContext:
    communication_id = UUID(str(job.payload["communication_id"]))
    row = conn.execute(
        """
        select c.case_id, i.customer_id, t.settings
        from communications c
        join collection_cases cc
          on cc.id = c.case_id and cc.tenant_id = c.tenant_id
        join invoices i
          on i.id = cc.invoice_id and i.tenant_id = cc.tenant_id
        join tenants t on t.id = c.tenant_id
        where c.id = %s and c.tenant_id = %s and c.direction = 'inbound'
        """,
        (communication_id, job.tenant_id),
    ).fetchone()
    if row is None:
        raise LookupError(f"inbound communication {communication_id} not found")

    case_id, customer_id, settings = row
    raw_extracted = job.payload.get("extracted", {})
    extracted = dict(raw_extracted) if isinstance(raw_extracted, Mapping) else {}
    return RouteContext(
        conn=conn,
        tenant_id=job.tenant_id,
        case_id=case_id,
        communication_id=communication_id,
        customer_id=customer_id,
        extracted=extracted,
        settings=dict(settings),
    )


def route_reply(conn: psycopg.Connection[Any], job: Job) -> None:
    """Apply one classified label; no LLM call or raw-message interpretation."""

    context = _context(conn, job)
    label = str(job.payload.get("label", ""))
    floor = _confidence_floor(context.settings)
    raw_confidence = job.payload.get("confidence")
    try:
        confidence = float(raw_confidence)
    except (TypeError, ValueError):
        confidence = float("nan")

    if not (0 <= confidence <= 1) or confidence < floor:
        transition(conn, context.case_id, Event.ESCALATE, actor=SYSTEM)
        action = "escalate_low_confidence"
    else:
        handler = ACTIONS.get(label)
        if handler is None:
            transition(conn, context.case_id, Event.ESCALATE, actor=SYSTEM)
            action = "escalate_unknown_label"
        else:
            action = handler(context)

    audit(
        conn,
        "system",
        None,
        "reply_routed",
        "communication",
        context.communication_id,
        after={
            "case_id": str(context.case_id),
            "label": label,
            "confidence": confidence if 0 <= confidence <= 1 else None,
            "confidence_floor": floor,
            "action": action,
        },
    )
