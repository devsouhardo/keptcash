"""Customer detail (planning pack §5, API §9), part 4 of #202.

Golden rule: exactly one definition of outstanding/overdue math in the
codebase — this module imports `total_ar_cents`/`overdue_cents` from
`app.metrics` (the same functions `/dashboard` uses) rather than re-deriving
them per customer.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from ..auth import CurrentUser, current_user
from ..metrics import InvoiceRow, overdue_cents, total_ar_cents
from ..tenancy import tenant_connection

router = APIRouter()


@router.get("/customers/{customer_id}")
def get_customer(
    customer_id: UUID,
    user: CurrentUser = Depends(current_user),  # noqa: B008
) -> dict[str, object]:
    """One customer's outstanding/overdue totals, promise record, and open invoices.

    A cross-tenant id 404s (never 403 — existence must not leak): the
    explicit `tenant_id` filter plus RLS both narrow the same row, so a
    foreign customer id simply matches nothing (same pattern as `get_invoice`).
    """

    with tenant_connection(user.tenant_id) as conn:
        customer_row = conn.execute(
            "select id, name from customers where tenant_id = %s and id = %s",
            (user.tenant_id, customer_id),
        ).fetchone()
        if customer_row is None:
            raise HTTPException(status_code=404, detail="Customer not found")

        invoice_rows = conn.execute(
            """
            select id, number, amount_cents, balance_cents, issued_date, due_date, status
            from invoices
            where tenant_id = %s and customer_id = %s
            """,
            (user.tenant_id, customer_id),
        ).fetchall()

        promise_rows = conn.execute(
            """
            select p.status, count(*)
            from promises_to_pay p
            join collection_cases cc on cc.id = p.case_id
            join invoices i on i.id = cc.invoice_id
            where p.tenant_id = %s and i.customer_id = %s
            group by p.status
            """,
            (user.tenant_id, customer_id),
        ).fetchall()

    _, customer_name = customer_row

    as_of = datetime.now(UTC).date()
    invoices = [
        InvoiceRow(
            amount_cents=amount_cents,
            balance_cents=balance_cents,
            issued_date=issued_date,
            due_date=due_date,
        )
        for _, _, amount_cents, balance_cents, issued_date, due_date, _ in invoice_rows
    ]

    promise_counts = {"kept": 0, "broken": 0}
    for status, count in promise_rows:
        if status in promise_counts:
            promise_counts[status] = count

    open_invoices = [
        {
            "id": str(invoice_id),
            "number": number,
            "amount_cents": amount_cents,
            "balance_cents": balance_cents,
            "due_date": due_date.isoformat(),
            "status": status,
        }
        for invoice_id, number, amount_cents, balance_cents, _, due_date, status in invoice_rows
        if balance_cents > 0
    ]

    return {
        "id": str(customer_id),
        "name": customer_name,
        "total_outstanding_cents": total_ar_cents(invoices),
        "overdue_cents": overdue_cents(invoices, as_of),
        "promises": promise_counts,
        "open_invoices": open_invoices,
    }
