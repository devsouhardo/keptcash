"""Validate and store customer payment promises (#27a).

The extracted `{promised_date?, promised_amount_cents?}` payload comes from
the LLM classifier (issue #26/#115) and is untrusted per golden rule 3: this
module is the only place that turns it into a fact, by validating it against
the invoice balance and tenant policy before ever writing a row or moving
case state.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import psycopg

from ..audit import audit
from ..queue import Job, enqueue
from .state import SYSTEM, Event, transition

DEFAULT_MAX_PROMISE_DAYS = 60
DEFAULT_MAX_PROMISE_BREAKS = 2

REASON_UNPARSEABLE_DATE = "promise_date_unparseable"
REASON_PAST_DATE = "promise_date_not_in_future"
REASON_DATE_TOO_FAR_OUT = "promise_date_too_far_out"
REASON_NON_POSITIVE_AMOUNT = "promise_amount_non_positive"
REASON_AMOUNT_EXCEEDS_BALANCE = "promise_amount_exceeds_balance"


def today() -> date:
    """Wall-clock date, isolated so tests can pin it deterministically."""
    return datetime.now(UTC).date()


def _max_promise_days(settings: Mapping[str, object]) -> int:
    value = settings.get("max_promise_days", DEFAULT_MAX_PROMISE_DAYS)
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and value > 0
        else DEFAULT_MAX_PROMISE_DAYS
    )


def _max_promise_breaks(settings: Mapping[str, object]) -> int:
    value = settings.get("max_promise_breaks", DEFAULT_MAX_PROMISE_BREAKS)
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and value > 0
        else DEFAULT_MAX_PROMISE_BREAKS
    )


def _reject(
    conn: psycopg.Connection[Any],
    case_id: UUID,
    communication_id: UUID,
    reason: str,
    extracted: Mapping[str, object],
) -> None:
    transition(conn, case_id, Event.ESCALATE, actor=SYSTEM)
    audit(
        conn,
        "system",
        None,
        "promise_rejected",
        "communication",
        communication_id,
        after={"case_id": str(case_id), "reason": reason, "extracted": dict(extracted)},
    )


def record_promise(conn: psycopg.Connection[Any], job: Job) -> None:
    """Validate the extracted promise and either store it or escalate."""

    case_id = UUID(str(job.payload["case_id"]))
    communication_id = UUID(str(job.payload["communication_id"]))
    extracted = {
        key: job.payload[key]
        for key in ("promised_date", "promised_amount_cents")
        if key in job.payload
    }

    row = conn.execute(
        """
        select cc.state, i.balance_cents, t.settings
        from collection_cases cc
        join invoices i on i.id = cc.invoice_id and i.tenant_id = cc.tenant_id
        join tenants t on t.id = cc.tenant_id
        where cc.id = %s and cc.tenant_id = %s
        """,
        (case_id, job.tenant_id),
    ).fetchone()
    if row is None:
        raise LookupError(f"collection case {case_id} not found")
    state, balance_cents, settings = row

    raw_date = job.payload.get("promised_date")
    try:
        promised_date = date.fromisoformat(raw_date) if isinstance(raw_date, str) else None
    except ValueError:
        promised_date = None
    if promised_date is None:
        _reject(conn, case_id, communication_id, REASON_UNPARSEABLE_DATE, extracted)
        return

    current = today()
    if promised_date <= current:
        _reject(conn, case_id, communication_id, REASON_PAST_DATE, extracted)
        return
    if (promised_date - current).days > _max_promise_days(dict(settings)):
        _reject(conn, case_id, communication_id, REASON_DATE_TOO_FAR_OUT, extracted)
        return

    raw_amount = job.payload.get("promised_amount_cents")
    if raw_amount is None:
        amount_cents = balance_cents
    elif isinstance(raw_amount, int) and not isinstance(raw_amount, bool):
        amount_cents = raw_amount
    else:
        _reject(conn, case_id, communication_id, REASON_NON_POSITIVE_AMOUNT, extracted)
        return

    if amount_cents <= 0:
        _reject(conn, case_id, communication_id, REASON_NON_POSITIVE_AMOUNT, extracted)
        return
    if amount_cents > balance_cents:
        _reject(conn, case_id, communication_id, REASON_AMOUNT_EXCEEDS_BALANCE, extracted)
        return

    conn.execute(
        """
        update promises_to_pay
        set status = 'superseded'
        where tenant_id = %s and case_id = %s and status = 'open'
        """,
        (job.tenant_id, case_id),
    )
    inserted = conn.execute(
        """
        insert into promises_to_pay
          (tenant_id, case_id, amount_cents, promised_date, source_communication_id, status)
        values (%s, %s, %s, %s, %s, 'open')
        returning id
        """,
        (job.tenant_id, case_id, amount_cents, promised_date, communication_id),
    ).fetchone()
    assert inserted is not None
    promise_id = inserted[0]

    if state != "PROMISE_TO_PAY":
        transition(conn, case_id, Event.REPLY_PROMISE, actor=SYSTEM)

    audit(
        conn,
        "system",
        None,
        "promise_recorded",
        "promise_to_pay",
        promise_id,
        after={
            "case_id": str(case_id),
            "amount_cents": amount_cents,
            "promised_date": promised_date.isoformat(),
        },
    )


def watch_promises(conn: psycopg.Connection[Any], job: Job) -> None:
    """Break overdue promises and run the break-count ladder (#27, part 2).

    Promise-date theater is the risk: a customer can name a date just to end
    the conversation, never intending to pay. Every open promise past its
    date with the invoice still owed is broken here; the case gets one retry
    (a fresh diagnosis) before further breaks put a human in the loop for
    good. `break_count` is a plain counter column, not case state, so it is
    updated directly rather than through `transition()`.
    """

    tenant_id = job.tenant_id
    current = today()

    rows = conn.execute(
        """
        select p.id, p.case_id, t.settings, cc.break_count
        from promises_to_pay p
        join collection_cases cc on cc.id = p.case_id and cc.tenant_id = p.tenant_id
        join invoices i on i.id = cc.invoice_id and i.tenant_id = cc.tenant_id
        join tenants t on t.id = p.tenant_id
        where p.tenant_id = %s
          and p.status = 'open'
          and p.promised_date < %s
          and i.balance_cents > 0
        order by p.id
        """,
        (tenant_id, current),
    ).fetchall()

    for promise_id, case_id, settings, break_count in rows:
        # Idempotency belt: only an 'open' promise flips, and it flips once.
        broken = conn.execute(
            "update promises_to_pay set status = 'broken' where id = %s and status = 'open'",
            (promise_id,),
        )
        if broken.rowcount == 0:
            continue

        new_break_count = break_count + 1
        conn.execute(
            "update collection_cases set break_count = %s where id = %s",
            (new_break_count, case_id),
        )
        audit(
            conn,
            "system",
            None,
            "promise_broken",
            "promise_to_pay",
            promise_id,
            before={"status": "open"},
            after={"status": "broken", "case_id": str(case_id)},
        )
        audit(
            conn,
            "system",
            None,
            "break_count_incremented",
            "collection_case",
            case_id,
            before={"break_count": break_count},
            after={"break_count": new_break_count},
        )

        transition(conn, case_id, Event.PROMISE_BROKEN, actor=SYSTEM)

        if new_break_count < _max_promise_breaks(dict(settings)):
            transition(conn, case_id, Event.RETRY, actor=SYSTEM)
            enqueue(conn, "diagnose_case", {"case_id": str(case_id)}, tenant_id)
        else:
            transition(conn, case_id, Event.ESCALATE, actor=SYSTEM)


def mark_promise_kept(conn: psycopg.Connection[Any], case_id: UUID) -> None:
    """Mark the case's open promise kept once its invoice balance hits zero.

    Called by the payment-matching path (#31, not built yet) once a payment
    zeroes the balance. This only marks the promise; closing the case is
    matching's decision, not this function's.
    """

    row = conn.execute(
        """
        select p.id
        from promises_to_pay p
        join collection_cases cc on cc.id = p.case_id and cc.tenant_id = p.tenant_id
        join invoices i on i.id = cc.invoice_id and i.tenant_id = cc.tenant_id
        where p.case_id = %s and p.status = 'open' and i.balance_cents = 0
        """,
        (case_id,),
    ).fetchone()
    if row is None:
        return
    promise_id = row[0]

    updated = conn.execute(
        "update promises_to_pay set status = 'kept' where id = %s and status = 'open'",
        (promise_id,),
    )
    if updated.rowcount == 0:
        return

    audit(
        conn,
        "system",
        None,
        "promise_kept",
        "promise_to_pay",
        promise_id,
        before={"status": "open"},
        after={"status": "kept", "case_id": str(case_id)},
    )
