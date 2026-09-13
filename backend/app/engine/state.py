"""Collection case state machine (planning pack §10, golden rule 4).

The ONLY way a case changes state is `transition(conn, case_id, event, ...)`.
It decides WHETHER a move is legal; callers decide WHEN. Migration
0006_state_guard adds the DB-side belt: a trigger rejects any UPDATE of
`collection_cases.state` unless the transaction-local flag
`app.state_transition` is set, and only this function sets it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

import psycopg

from ..audit import audit
from ..notifications import notify


class Event(StrEnum):
    """Classified events that move a case. Each maps to §10 rows:

    DIAGNOSED       NEW → DIAGNOSING             case opened, diagnosis queued
    DRAFT_READY     DIAGNOSING → AWAITING_APPROVAL  grounded draft in the queue
    SENT            AWAITING_APPROVAL → CONTACTED   human clicked send
    RETRY           AWAITING_APPROVAL | CONTACTED | BROKEN → DIAGNOSING
                    draft rejected / new approach needed / one retry after a break
    REPLY_PROMISE   CONTACTED → PROMISE_TO_PAY      reply classified as a dated promise
    REPLY_DISPUTE   CONTACTED → DISPUTED            reply classified as a dispute
    PROMISE_KEPT    PROMISE_TO_PAY → CLOSED         promised payment landed
    PROMISE_BROKEN  PROMISE_TO_PAY → BROKEN         promise date passed unpaid
    ESCALATE        DIAGNOSING | CONTACTED | BROKEN | DISPUTED → HUMAN_REVIEW
                    AI stops; a person owns the case
    RESUME          DISPUTED → CONTACTED            dispute resolved, collection resumes
    REACTIVATE      HUMAN_REVIEW → CONTACTED        person hands the case back
    HUMAN_CLOSE     HUMAN_REVIEW → CLOSED           written off / closed by a human
    PAID            any live state → CLOSED         payment matched
    """

    DIAGNOSED = "DIAGNOSED"
    DRAFT_READY = "DRAFT_READY"
    SENT = "SENT"
    RETRY = "RETRY"
    REPLY_PROMISE = "REPLY_PROMISE"
    REPLY_DISPUTE = "REPLY_DISPUTE"
    PROMISE_KEPT = "PROMISE_KEPT"
    PROMISE_BROKEN = "PROMISE_BROKEN"
    ESCALATE = "ESCALATE"
    RESUME = "RESUME"
    REACTIVATE = "REACTIVATE"
    HUMAN_CLOSE = "HUMAN_CLOSE"
    PAID = "PAID"


# (current_state, event) → next_state. This dict IS the §10 table.
TRANSITIONS: dict[tuple[str, Event], str] = {
    ("NEW", Event.DIAGNOSED): "DIAGNOSING",
    ("DIAGNOSING", Event.DRAFT_READY): "AWAITING_APPROVAL",
    ("DIAGNOSING", Event.ESCALATE): "HUMAN_REVIEW",
    ("AWAITING_APPROVAL", Event.SENT): "CONTACTED",
    ("AWAITING_APPROVAL", Event.RETRY): "DIAGNOSING",
    ("CONTACTED", Event.REPLY_PROMISE): "PROMISE_TO_PAY",
    ("CONTACTED", Event.REPLY_DISPUTE): "DISPUTED",
    ("CONTACTED", Event.RETRY): "DIAGNOSING",
    ("CONTACTED", Event.ESCALATE): "HUMAN_REVIEW",
    ("PROMISE_TO_PAY", Event.PROMISE_KEPT): "CLOSED",
    ("PROMISE_TO_PAY", Event.PROMISE_BROKEN): "BROKEN",
    ("BROKEN", Event.RETRY): "DIAGNOSING",
    ("BROKEN", Event.ESCALATE): "HUMAN_REVIEW",
    ("DISPUTED", Event.RESUME): "CONTACTED",
    ("DISPUTED", Event.ESCALATE): "HUMAN_REVIEW",
    ("HUMAN_REVIEW", Event.REACTIVATE): "CONTACTED",
    ("HUMAN_REVIEW", Event.HUMAN_CLOSE): "CLOSED",
}
LIVE_STATES = frozenset(state for state, _ in TRANSITIONS)
TRANSITIONS.update({(state, Event.PAID): "CLOSED" for state in LIVE_STATES})


@dataclass(frozen=True)
class Actor:
    """Who caused the transition, as recorded in audit_log."""

    type: Literal["user", "agent", "system"]
    id: UUID | None = None


SYSTEM = Actor("system")


class InvalidTransition(Exception):
    """The (state, event) pair is not a §10 row."""


def transition(
    conn: psycopg.Connection[Any],
    case_id: UUID,
    event: Event,
    *,
    actor: Actor,
    agent_run_id: UUID | None = None,
) -> str:
    """Move a case per §10 and audit it; returns the new state.

    Runs inside the caller's tenant-scoped transaction. The row is locked so
    two concurrent events cannot both read the same starting state.
    """

    row = conn.execute(
        "select state, tenant_id from collection_cases where id = %s for update", (case_id,)
    ).fetchone()
    if row is None:
        raise LookupError(f"collection case {case_id} not found")
    current, tenant_id = row

    nxt = TRANSITIONS.get((current, event))
    if nxt is None:
        raise InvalidTransition(f"{current} + {event.value} is not a §10 transition")

    # Flag on, update, flag off: the guard trigger only accepts this window.
    conn.execute("select set_config('app.state_transition', '1', true)")
    conn.execute(
        """
        update collection_cases
        set state = %s,
            closed_at = case when %s = 'CLOSED' then now() else closed_at end
        where id = %s
        """,
        (nxt, nxt, case_id),
    )
    conn.execute("select set_config('app.state_transition', '', true)")

    audit(
        conn,
        actor.type,
        actor.id,
        "case_transition",
        "collection_case",
        case_id,
        before={"state": current},
        after={"state": nxt, "event": event.value},
        agent_run_id=agent_run_id,
    )

    if nxt == "AWAITING_APPROVAL":
        notify(conn, tenant_id, "approval_pending", {"case_id": str(case_id)}, case_id=case_id)

    return nxt
