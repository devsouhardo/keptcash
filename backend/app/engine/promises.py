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
from ..queue import Job
from .state import SYSTEM, Event, transition

DEFAULT_MAX_PROMISE_DAYS = 60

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
