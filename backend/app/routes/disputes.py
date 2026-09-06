"""The disputes queue and detail (API §9, planning pack §5): open disputes
across cases, and one dispute's prepared side-by-side context for the human
who resolves it. Resolution itself is `POST /cases/{id}/resolve-dispute`
(`cases.py`) — manager-only there; both routes here are read-only for staff.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from ..auth import CurrentUser, current_user
from ..engine.disputes import prepared_context
from ..tenancy import tenant_connection

router = APIRouter()

_QUEUE_COLUMNS = """
    d.id, d.case_id, d.reason_claimed, d.flagged_at, d.resolution, d.outcome_amount_cents,
    cc.state, i.id, i.number, i.balance_cents, i.due_date, c.name
"""


def _serialize_queue_row(row: tuple[Any, ...]) -> dict[str, object]:
    (
        dispute_id, case_id, reason_claimed, flagged_at, resolution, outcome_amount_cents,
        state, invoice_id, number, balance_cents, due_date, customer_name,
    ) = row
    return {
        "id": str(dispute_id),
        "case_id": str(case_id),
        "reason_claimed": reason_claimed,
        "flagged_at": flagged_at.isoformat(),
        "resolution": resolution,
        "outcome_amount_cents": outcome_amount_cents,
        "state": state,
        "invoice": {
            "id": str(invoice_id),
            "number": number,
            "balance_cents": balance_cents,
            "due_date": due_date.isoformat(),
        },
        "customer": {"name": customer_name},
    }


@router.get("/disputes")
def list_disputes(
    status: str = "open",
    user: CurrentUser = Depends(current_user),  # noqa: B008
) -> dict[str, object]:
    """The open-disputes queue (or resolved, via ?status=resolved), oldest first."""

    if status not in ("open", "resolved"):
        raise HTTPException(status_code=422, detail="status must be 'open' or 'resolved'")
    resolution_filter = "d.resolution is null" if status == "open" else "d.resolution is not null"

    with tenant_connection(user.tenant_id) as conn:
        rows = conn.execute(
            f"""
            select {_QUEUE_COLUMNS}
            from disputes d
            join collection_cases cc on cc.id = d.case_id and cc.tenant_id = d.tenant_id
            join invoices i on i.id = cc.invoice_id
            join customers c on c.id = i.customer_id
            where d.tenant_id = %s and {resolution_filter}
            order by d.flagged_at asc, d.id asc
            """,
            (user.tenant_id,),
        ).fetchall()

    return {"items": [_serialize_queue_row(row) for row in rows]}


@router.get("/disputes/{dispute_id}")
def get_dispute(
    dispute_id: UUID,
    user: CurrentUser = Depends(current_user),  # noqa: B008
) -> dict[str, object]:
    """One dispute: its case, and the prepared side-by-side context (#29).

    A foreign tenant's id 404s (never 403 — existence must not leak).
    """

    with tenant_connection(user.tenant_id) as conn:
        row = conn.execute(
            """
            select d.id, d.case_id, d.reason_claimed, d.flagged_at, d.resolution,
                   d.outcome_amount_cents, d.resolved_by,
                   cc.state, i.id, i.number, i.balance_cents, i.due_date, c.name
            from disputes d
            join collection_cases cc on cc.id = d.case_id and cc.tenant_id = d.tenant_id
            join invoices i on i.id = cc.invoice_id
            join customers c on c.id = i.customer_id
            where d.tenant_id = %s and d.id = %s
            """,
            (user.tenant_id, dispute_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Dispute not found")
        (
            _, case_id, reason_claimed, flagged_at, resolution, outcome_amount_cents,
            resolved_by, state, invoice_id, number, balance_cents, due_date, customer_name,
        ) = row
        context = prepared_context(conn, user.tenant_id, case_id, reason_claimed, None)

    return {
        "id": str(dispute_id),
        "case_id": str(case_id),
        "reason_claimed": reason_claimed,
        "flagged_at": flagged_at.isoformat(),
        "resolution": resolution,
        "outcome_amount_cents": outcome_amount_cents,
        "resolved_by": str(resolved_by) if resolved_by else None,
        "case": {
            "id": str(case_id),
            "state": state,
            "invoice": {
                "id": str(invoice_id),
                "number": number,
                "balance_cents": balance_cents,
                "due_date": due_date.isoformat(),
            },
            "customer": {"name": customer_name},
        },
        "context": context,
    }
