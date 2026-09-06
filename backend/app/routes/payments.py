"""Unmatched payments queue + manual match (#59, part 2 of #31).

Payments the exact matcher could not place wait here for a person. Each
carries up to five candidate open invoices of the same customer, nearest
balance first. `POST /payments/{id}/match` applies the human's pick through
the same `apply_match` the exact path uses, so partial vs full behaviour is
identical: partial reduces the balance and leaves the case alone; full keeps
the promise and closes the case.

Idempotency: the `payment_matched` audit row IS the record of the original
result, so a replay with the same `Idempotency-Key` is answered from it and
any other attempt to re-match an already-matched payment is a 409.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

from ..auth import CurrentUser, current_user, require_role
from ..engine.matching import apply_match
from ..engine.state import Actor
from ..tenancy import tenant_connection

router = APIRouter()

CANDIDATE_LIMIT = 5


def _candidates(
    conn: psycopg.Connection[Any], tenant_id: UUID, customer_id: UUID | None, amount_cents: int
) -> list[dict[str, object]]:
    if customer_id is None:
        return []
    rows = conn.execute(
        """
        select id, number, balance_cents, due_date
        from invoices
        where tenant_id = %s and customer_id = %s and balance_cents > 0
        order by abs(balance_cents - %s), due_date, id
        limit %s
        """,
        (tenant_id, customer_id, amount_cents, CANDIDATE_LIMIT),
    ).fetchall()
    return [
        {
            "id": str(invoice_id),
            "number": number,
            "balance_cents": balance_cents,
            "due_date": due_date.isoformat(),
        }
        for invoice_id, number, balance_cents, due_date in rows
    ]


@router.get("/payments/unmatched")
def list_unmatched(user: CurrentUser = Depends(current_user)) -> dict[str, object]:  # noqa: B008
    """Unmatched payments, oldest first, each with its candidate invoices."""

    with tenant_connection(user.tenant_id) as conn:
        rows = conn.execute(
            """
            select p.id, p.amount_cents, p.received_date, p.customer_id, c.name
            from payments p
            left join customers c on c.id = p.customer_id
            where p.tenant_id = %s and p.matched_invoice_id is null
            order by p.received_date, p.id
            """,
            (user.tenant_id,),
        ).fetchall()
        items = [
            {
                "id": str(payment_id),
                "amount_cents": amount_cents,
                "received_date": received_date.isoformat(),
                "customer": (
                    {"id": str(customer_id), "name": name} if customer_id is not None else None
                ),
                "candidates": _candidates(conn, user.tenant_id, customer_id, amount_cents),
            }
            for payment_id, amount_cents, received_date, customer_id, name in rows
        ]
    return {"items": items}


@router.get("/payments/matched")
def list_matched(user: CurrentUser = Depends(current_user)) -> dict[str, object]:  # noqa: B008
    """Matched history, newest first, for the payments screen."""

    with tenant_connection(user.tenant_id) as conn:
        rows = conn.execute(
            """
            select p.id, p.amount_cents, p.received_date, p.matched_by, i.id, i.number, c.name
            from payments p
            join invoices i on i.id = p.matched_invoice_id
            left join customers c on c.id = p.customer_id
            where p.tenant_id = %s
            order by p.received_date desc, p.id desc
            limit 200
            """,
            (user.tenant_id,),
        ).fetchall()
    return {
        "items": [
            {
                "id": str(payment_id),
                "amount_cents": amount_cents,
                "received_date": received_date.isoformat(),
                "matched_by": matched_by,
                "invoice": {"id": str(invoice_id), "number": number},
                "customer_name": customer_name,
            }
            for payment_id, amount_cents, received_date, matched_by, invoice_id, number,
            customer_name in rows
        ]
    }


class MatchBody(BaseModel):
    invoice_id: UUID


def _result(
    conn: psycopg.Connection[Any], payment_id: UUID, invoice_id: UUID, balance_cents: int
) -> dict[str, object]:
    case = conn.execute(
        "select id, state from collection_cases where invoice_id = %s", (invoice_id,)
    ).fetchone()
    return {
        "payment_id": str(payment_id),
        "invoice_id": str(invoice_id),
        "balance_cents": balance_cents,
        "case": {"id": str(case[0]), "state": case[1]} if case else None,
    }


@router.post("/payments/{payment_id}/match")
def match_payment(
    payment_id: UUID,
    body: MatchBody,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: CurrentUser = Depends(require_role("staff")),  # noqa: B008
) -> dict[str, object]:
    """A person resolves an unmatched payment against one of their invoices."""

    with tenant_connection(user.tenant_id) as conn:
        payment = conn.execute(
            """
            select amount_cents, matched_invoice_id
            from payments
            where tenant_id = %s and id = %s
            for update
            """,
            (user.tenant_id, payment_id),
        ).fetchone()
        if payment is None:
            raise HTTPException(status_code=404, detail="Payment not found")
        amount_cents, matched_invoice_id = payment

        if matched_invoice_id is not None:
            if idempotency_key is not None:
                original = conn.execute(
                    """
                    select after
                    from audit_log
                    where entity_type = 'payment' and entity_id = %s
                      and action = 'payment_matched' and after->>'idempotency_key' = %s
                    """,
                    (payment_id, idempotency_key),
                ).fetchone()
                if original is not None:
                    return _result(
                        conn, payment_id, matched_invoice_id, int(original[0]["balance_cents"])
                    )
            raise HTTPException(
                status_code=409,
                detail={"code": "already_matched", "invoice_id": str(matched_invoice_id)},
            )

        invoice = conn.execute(
            "select balance_cents from invoices where tenant_id = %s and id = %s",
            (user.tenant_id, body.invoice_id),
        ).fetchone()
        if invoice is None:
            raise HTTPException(status_code=404, detail="Invoice not found")
        if invoice[0] <= 0:
            raise HTTPException(status_code=409, detail={"code": "invoice_not_open"})
        if amount_cents > invoice[0]:
            raise HTTPException(
                status_code=422,
                detail={"code": "amount_exceeds_balance", "balance_cents": invoice[0]},
            )

        new_balance = apply_match(
            conn,
            payment_id,
            body.invoice_id,
            matched_by="human",
            actor=Actor("user", user.id),
            idempotency_key=idempotency_key,
        )
        return _result(conn, payment_id, body.invoice_id, new_balance)
