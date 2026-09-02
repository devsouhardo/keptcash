"""Collection cases: the priority work queue and one case's detail (API §9).

Queue order is days-overdue desc, then balance desc — the oldest, largest
money first. `days_overdue` reuses `app.metrics.days_overdue` so there is
exactly one definition of "how late" in the codebase.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from ..auth import CurrentUser, current_user
from ..metrics import InvoiceRow, days_overdue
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
    return _serialize(row, datetime.now(UTC).date())
