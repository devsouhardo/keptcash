"""Collection cases: the priority work queue, one case's detail, and the
human-send gate (approve-send / reject-draft) (API §9, planning pack §5, §11).

Queue order is days-overdue desc, then balance desc — the oldest, largest
money first. `days_overdue` reuses `app.metrics.days_overdue` so there is
exactly one definition of "how late" in the codebase.

Approvals: every decision is an `approvals` row. An `Idempotency-Key` header
makes a replayed decision return its original result (looked up by
tenant + key) instead of acting twice. Human edits are NOT re-run through
the grounding checker: the person owns their edit, and the draft/sent diff
is exactly the signal we want to keep (§2.2).
"""

from __future__ import annotations

import difflib
from datetime import UTC, date, datetime
from typing import Any, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel

from ..audit import audit
from ..auth import CurrentUser, current_user, require_role
from ..engine.disputes import create_dispute
from ..engine.state import Actor, Event, InvalidTransition, transition
from ..metrics import InvoiceRow, days_overdue
from ..queue import enqueue
from ..tenancy import tenant_connection

router = APIRouter()

CaseState = Literal[
    "NEW",
    "DIAGNOSING",
    "AWAITING_APPROVAL",
    "CONTACTED",
    "PROMISE_TO_PAY",
    "BROKEN",
    "DISPUTED",
    "HUMAN_REVIEW",
    "CLOSED",
]

_CASE_COLUMNS = """
    cc.id, cc.state, cc.blocker_type, cc.blocker_confidence, cc.evidence,
    cc.break_count, cc.opened_at, cc.closed_at,
    i.id, i.number, i.amount_cents, i.balance_cents, i.issued_date, i.due_date,
    i.po_reference, i.status,
    c.id, c.name
"""


def _serialize(row: tuple[Any, ...], as_of: date) -> dict[str, object]:
    (
        case_id,
        state,
        blocker_type,
        blocker_confidence,
        evidence,
        break_count,
        opened_at,
        closed_at,
        invoice_id,
        number,
        amount_cents,
        balance_cents,
        issued_date,
        due_date,
        po_reference,
        status,
        customer_id,
        customer_name,
    ) = row
    overdue = days_overdue(
        InvoiceRow(
            amount_cents=amount_cents,
            balance_cents=balance_cents,
            issued_date=issued_date,
            due_date=due_date,
        ),
        as_of,
    )
    return {
        "id": str(case_id),
        "state": state,
        "blocker_type": blocker_type,
        "blocker_confidence": blocker_confidence,
        "evidence": evidence,
        "break_count": break_count,
        "days_overdue": overdue,
        "opened_at": opened_at.isoformat(),
        "closed_at": closed_at.isoformat() if closed_at else None,
        "invoice": {
            "id": str(invoice_id),
            "number": number,
            "amount_cents": amount_cents,
            "balance_cents": balance_cents,
            "issued_date": issued_date.isoformat(),
            "due_date": due_date.isoformat(),
            "po_reference": po_reference,
            "status": status,
        },
        "customer": {"id": str(customer_id), "name": customer_name},
    }


@router.get("/cases")
def list_cases(
    state: CaseState | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    user: CurrentUser = Depends(current_user),  # noqa: B008
) -> dict[str, object]:
    """The work queue, plus per-state counts for the filter tabs."""

    conditions = ["cc.tenant_id = %s"]
    params: list[object] = [user.tenant_id]
    if state is not None:
        conditions.append("cc.state = %s")
        params.append(state)
    params.append(limit)

    with tenant_connection(user.tenant_id) as conn:
        rows = conn.execute(
            f"""
            select {_CASE_COLUMNS}
            from collection_cases cc
            join invoices i on i.id = cc.invoice_id
            join customers c on c.id = i.customer_id
            where {" and ".join(conditions)}
            order by i.due_date asc, i.balance_cents desc, cc.id
            limit %s
            """,
            params,
        ).fetchall()
        counts = conn.execute(
            "select state, count(*) from collection_cases where tenant_id = %s group by state",
            (user.tenant_id,),
        ).fetchall()

    as_of = datetime.now(UTC).date()
    return {
        "items": [_serialize(row, as_of) for row in rows],
        "counts": {row[0]: row[1] for row in counts},
    }


@router.get("/cases/{case_id}")
def get_case(
    case_id: UUID,
    user: CurrentUser = Depends(current_user),  # noqa: B008
) -> dict[str, object]:
    """One case with its invoice, customer, blocker and evidence refs.

    A foreign tenant's id 404s (never 403 — existence must not leak).
    """

    with tenant_connection(user.tenant_id) as conn:
        row = conn.execute(
            f"""
            select {_CASE_COLUMNS}
            from collection_cases cc
            join invoices i on i.id = cc.invoice_id
            join customers c on c.id = i.customer_id
            where cc.tenant_id = %s and cc.id = %s
            """,
            (user.tenant_id, case_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Case not found")
        draft = _latest_draft(conn, case_id)
    payload = _serialize(row, datetime.now(UTC).date())
    payload["draft"] = (
        {
            "communication_id": str(draft[0]),
            "draft_body": draft[1],
            "sent_body": draft[2],
            "reject_reason": draft[3],
        }
        if draft
        else None
    )
    return payload


# ------------------------------------------------------------- approval gate


class ApproveBody(BaseModel):
    edited_draft: str | None = None


class RejectBody(BaseModel):
    reason: str


class FlagDisputeBody(BaseModel):
    reason: str | None = None
    reason_claimed: str | None = None


class ResolveDisputeBody(BaseModel):
    resolution: str
    outcome_amount_cents: int
    escalate: bool = False


def _latest_draft(conn: psycopg.Connection[Any], case_id: UUID) -> tuple[Any, ...] | None:
    return conn.execute(
        """
        select id, draft_body, sent_body, reject_reason
        from communications
        where case_id = %s and direction = 'outbound' and draft_body is not null
        order by occurred_at desc, id desc
        limit 1
        """,
        (case_id,),
    ).fetchone()


def _replay(conn: psycopg.Connection[Any], key: str | None) -> dict[str, object] | None:
    if key is None:
        return None
    row = conn.execute(
        """
        select a.case_id, a.communication_id, a.decision, a.was_edited,
               c.draft_body, c.sent_body
        from approvals a
        join communications c on c.id = a.communication_id
        where a.idempotency_key = %s
        """,
        (key,),
    ).fetchone()
    if row is None:
        return None
    case_id, comm_id, decision, was_edited, draft_body, sent_body = row
    chars = _chars_changed(draft_body, sent_body) if decision == "approved" else None
    return _decision_payload(case_id, comm_id, decision, was_edited, chars)


def _decision_payload(
    case_id: UUID, comm_id: UUID, decision: str, was_edited: bool | None,
    chars_changed: int | None = None,
) -> dict[str, object]:
    return {
        "case_id": str(case_id),
        "communication_id": str(comm_id),
        "decision": decision,
        "was_edited": was_edited,
        "chars_changed": chars_changed,
        "state": "CONTACTED" if decision == "approved" else "DIAGNOSING",
    }


def _awaiting_approval(conn: psycopg.Connection[Any], tenant_id: UUID, case_id: UUID) -> None:
    row = conn.execute(
        "select state from collection_cases where tenant_id = %s and id = %s for update",
        (tenant_id, case_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Case not found")
    if row[0] != "AWAITING_APPROVAL":
        raise HTTPException(status_code=409, detail={"code": "invalid_state", "state": row[0]})


def _chars_changed(before: str, after: str) -> int:
    """Characters inserted + deleted between draft and sent text."""
    changed = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, before, after).get_opcodes():
        if tag != "equal":
            changed += (i2 - i1) + (j2 - j1)
    return changed


@router.post("/cases/{case_id}/flag-dispute")
def flag_dispute_route(
    case_id: UUID,
    body: FlagDisputeBody,
    user: CurrentUser = Depends(require_role("staff")),  # noqa: B008
) -> dict[str, object]:
    """Staff flags a customer claim: create the dispute and move → DISPUTED."""

    reason = body.reason_claimed if body.reason_claimed is not None else body.reason
    if reason is None or not reason.strip():
        raise HTTPException(status_code=422, detail="reason_claimed must not be blank")

    with tenant_connection(user.tenant_id) as conn:
        try:
            dispute_id, state = create_dispute(
                conn,
                user.tenant_id,
                case_id,
                reason.strip(),
                actor=Actor("user", user.id),
            )
        except LookupError as error:
            raise HTTPException(status_code=404, detail="Case not found") from error
        except InvalidTransition as error:
            raise HTTPException(
                status_code=409,
                detail={"code": "invalid_state", "state": str(error).split(" + ", 1)[0]},
            ) from error
    return {"case_id": str(case_id), "dispute_id": str(dispute_id), "state": state}


@router.post("/cases/{case_id}/resolve-dispute")
def resolve_dispute(
    case_id: UUID,
    body: ResolveDisputeBody,
    user: CurrentUser = Depends(require_role("manager")),  # noqa: B008
) -> dict[str, object]:
    """Manager records the human resolution and resumes or escalates the case."""

    resolution = body.resolution.strip()
    if not resolution:
        raise HTTPException(status_code=422, detail="resolution must not be blank")
    if body.outcome_amount_cents < 0:
        raise HTTPException(status_code=422, detail="outcome_amount_cents must not be negative")

    with tenant_connection(user.tenant_id) as conn:
        row = conn.execute(
            """
            select d.id, cc.state
            from disputes d
            join collection_cases cc
              on cc.id = d.case_id and cc.tenant_id = d.tenant_id
            where d.tenant_id = %s and d.case_id = %s and d.resolution is null
            order by d.flagged_at desc, d.id desc
            limit 1
            for update of d, cc
            """,
            (user.tenant_id, case_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Open dispute not found")
        dispute_id, state = row
        if state != "DISPUTED":
            raise HTTPException(
                status_code=409,
                detail={"code": "invalid_state", "state": state},
            )

        conn.execute(
            """
            update disputes
            set resolution = %s, outcome_amount_cents = %s, resolved_by = %s
            where tenant_id = %s and id = %s
            """,
            (
                resolution,
                body.outcome_amount_cents,
                user.id,
                user.tenant_id,
                dispute_id,
            ),
        )
        event = Event.ESCALATE if body.escalate else Event.RESUME
        next_state = transition(conn, case_id, event, actor=Actor("user", user.id))
        audit(
            conn,
            "user",
            user.id,
            "dispute_resolved",
            "dispute",
            dispute_id,
            after={
                "case_id": str(case_id),
                "resolution": resolution,
                "outcome_amount_cents": body.outcome_amount_cents,
                "resolved_by": str(user.id),
                "escalate": body.escalate,
                "state": next_state,
            },
        )
    return {
        "case_id": str(case_id),
        "dispute_id": str(dispute_id),
        "resolution": resolution,
        "outcome_amount_cents": body.outcome_amount_cents,
        "resolved_by": str(user.id),
        "state": next_state,
    }


@router.post("/cases/{case_id}/approve-send")
def approve_send(
    case_id: UUID,
    body: ApproveBody,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: CurrentUser = Depends(require_role("staff")),  # noqa: B008
) -> dict[str, object]:
    """Human clicks send: record the decision + edit, queue delivery, → CONTACTED."""

    if body.edited_draft is not None and not body.edited_draft.strip():
        raise HTTPException(status_code=422, detail="edited_draft must not be blank")

    with tenant_connection(user.tenant_id) as conn:
        if replay := _replay(conn, idempotency_key):
            return replay
        _awaiting_approval(conn, user.tenant_id, case_id)
        draft = _latest_draft(conn, case_id)
        if draft is None:
            raise HTTPException(status_code=409, detail={"code": "no_draft"})
        comm_id, draft_body, _, _ = draft
        sent_body = body.edited_draft if body.edited_draft is not None else draft_body
        was_edited = sent_body != draft_body
        chars_changed = _chars_changed(draft_body, sent_body)

        conn.execute(
            "update communications set sent_body = %s where id = %s", (sent_body, comm_id)
        )
        conn.execute(
            """
            insert into approvals (tenant_id, case_id, communication_id, action_type, decided_by,
                                   decided_at, decision, was_edited, idempotency_key)
            values (%s, %s, %s, 'send_email', %s, now(), 'approved', %s, %s)
            """,
            (user.tenant_id, case_id, comm_id, user.id, was_edited, idempotency_key),
        )
        audit(
            conn,
            "user",
            user.id,
            "approval_decided",
            "communication",
            comm_id,
            after={
                "decision": "approved",
                "was_edited": was_edited,
                "chars_changed": chars_changed,
            },
        )
        enqueue(
            conn,
            "send_email",
            {"case_id": str(case_id), "communication_id": str(comm_id)},
            user.tenant_id,
        )
        transition(conn, case_id, Event.SENT, actor=Actor("user", user.id))
    return _decision_payload(case_id, comm_id, "approved", was_edited, chars_changed)


@router.post("/cases/{case_id}/reject-draft")
def reject_draft(
    case_id: UUID,
    body: RejectBody,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: CurrentUser = Depends(require_role("staff")),  # noqa: B008
) -> dict[str, object]:
    """Human rejects the draft with a reason: → DIAGNOSING and a fresh diagnosis."""

    reason = body.reason.strip()
    if not reason:
        raise HTTPException(status_code=422, detail="reason must not be blank")

    with tenant_connection(user.tenant_id) as conn:
        if replay := _replay(conn, idempotency_key):
            return replay
        _awaiting_approval(conn, user.tenant_id, case_id)
        draft = _latest_draft(conn, case_id)
        if draft is None:
            raise HTTPException(status_code=409, detail={"code": "no_draft"})
        comm_id = draft[0]

        conn.execute(
            "update communications set reject_reason = %s where id = %s", (reason, comm_id)
        )
        conn.execute(
            """
            insert into approvals (tenant_id, case_id, communication_id, action_type, decided_by,
                                   decided_at, decision, reason, idempotency_key)
            values (%s, %s, %s, 'send_email', %s, now(), 'rejected', %s, %s)
            """,
            (user.tenant_id, case_id, comm_id, user.id, reason, idempotency_key),
        )
        audit(
            conn,
            "user",
            user.id,
            "approval_decided",
            "communication",
            comm_id,
            after={"decision": "rejected", "reason": reason},
        )
        enqueue(conn, "diagnose_case", {"case_id": str(case_id)}, user.tenant_id)
        transition(conn, case_id, Event.RETRY, actor=Actor("user", user.id))
    return _decision_payload(case_id, comm_id, "rejected", None)
