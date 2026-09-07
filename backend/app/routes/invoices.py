"""Invoices list + detail (planning pack §5, API §9).

Golden rule: exactly one definition of an aging bucket boundary in the
codebase — this module imports `bucket_label`/`days_overdue` from
`app.metrics` (shipped in #10) rather than re-deriving the 30/60/90 day
thresholds. Bucket membership depends on "today", so it cannot be pushed into
a stable SQL predicate without duplicating those thresholds a second time;
instead every tenant-scoped row is fetched once, bucketed in Python through
the shared function, and paginated over that computed, sorted list with an
opaque keyset cursor (mirrors `app.audit`'s cursor shape).
"""

from __future__ import annotations

import base64
import binascii
import json
from datetime import UTC, date, datetime, time
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from ..auth import CurrentUser, current_user
from ..metrics import InvoiceRow, bucket_label, days_overdue
from ..tenancy import tenant_connection
from .cases import CaseState

router = APIRouter()


def _encode_cursor(due_date: date, invoice_id: UUID) -> str:
    value = json.dumps(
        {"due_date": due_date.isoformat(), "id": str(invoice_id)}, separators=(",", ":")
    )
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[date, UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded).decode())
        return date.fromisoformat(value["due_date"]), UUID(value["id"])
    except (
        ValueError,
        TypeError,
        KeyError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        binascii.Error,
    ) as exc:
        raise HTTPException(status_code=400, detail="Invalid invoices cursor") from exc


def _row_bucket(amount_cents: int, balance_cents: int, issued_date: date, due_date: date,
                 as_of: date) -> tuple[int, str | None]:
    overdue = days_overdue(
        InvoiceRow(
            amount_cents=amount_cents,
            balance_cents=balance_cents,
            issued_date=issued_date,
            due_date=due_date,
        ),
        as_of,
    )
    # Only an outstanding balance can be "overdue" — a paid-off invoice sits
    # in no bucket regardless of how far past its due date it is (mirrors
    # metrics._is_outstanding).
    bucket = bucket_label(overdue) if balance_cents > 0 else None
    return overdue, bucket


@router.get("/invoices")
def list_invoices(
    bucket: str | None = None,
    state: CaseState | None = None,
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    user: CurrentUser = Depends(current_user),  # noqa: B008
) -> dict[str, object]:
    """Synced invoices for the caller's tenant, filterable by aging bucket and case state.

    Each row carries its collection case's state and blocker (one case per
    invoice, `collection_cases.invoice_id` is unique); invoices without a case
    carry nulls and never match a `state` filter.
    """

    as_of = datetime.now(UTC).date()
    with tenant_connection(user.tenant_id) as conn:
        rows = conn.execute(
            """
            select i.id, i.number, i.amount_cents, i.balance_cents,
                   i.issued_date, i.due_date, i.status, c.name, cc.blocker_type, cc.state
            from invoices i
            join customers c on c.id = i.customer_id
            left join collection_cases cc on cc.invoice_id = i.id and cc.tenant_id = i.tenant_id
            where i.tenant_id = %s
            order by i.due_date asc, i.id asc
            """,
            (user.tenant_id,),
        ).fetchall()

    items: list[dict[str, Any]] = []
    for row in rows:
        (
            invoice_id,
            number,
            amount_cents,
            balance_cents,
            issued_date,
            due_date,
            status,
            customer_name,
            blocker,
            case_state,
        ) = row
        overdue, row_bucket = _row_bucket(amount_cents, balance_cents, issued_date, due_date, as_of)
        if bucket is not None and row_bucket != bucket:
            continue
        if state is not None and case_state != state:
            continue
        items.append(
            {
                "id": invoice_id,
                "number": number,
                "customer_name": customer_name,
                "amount_cents": amount_cents,
                "balance_cents": balance_cents,
                "due_date": due_date,
                "days_overdue": overdue,
                "bucket": row_bucket,
                "status": status,
                "blocker": blocker,
                "case_state": case_state,
            }
        )

    if cursor is not None:
        cursor_due, cursor_id = _decode_cursor(cursor)
        items = [item for item in items if (item["due_date"], item["id"]) > (cursor_due, cursor_id)]

    page = items[:limit]
    next_cursor = (
        _encode_cursor(page[-1]["due_date"], page[-1]["id"]) if len(items) > limit else None
    )

    return {
        "items": [
            {**item, "id": str(item["id"]), "due_date": item["due_date"].isoformat()}
            for item in page
        ],
        "next_cursor": next_cursor,
    }


@router.get("/invoices/{invoice_id}")
def get_invoice(
    invoice_id: UUID,
    user: CurrentUser = Depends(current_user),  # noqa: B008
) -> dict[str, object]:
    """One invoice + its customer + a chronological timeline.

    A cross-tenant id 404s (never 403 — existence must not leak): the
    explicit `tenant_id` filter plus RLS both narrow the same row, so a
    foreign invoice id simply matches nothing.
    """

    with tenant_connection(user.tenant_id) as conn:
        row = conn.execute(
            """
            select i.id, i.number, i.amount_cents, i.balance_cents, i.issued_date,
                   i.due_date, i.po_reference, i.status, i.synced_at, i.qbo_id,
                   c.id, c.name, c.terms, cc.blocker_type, cc.state
            from invoices i
            join customers c on c.id = i.customer_id
            left join collection_cases cc on cc.invoice_id = i.id and cc.tenant_id = i.tenant_id
            where i.tenant_id = %s and i.id = %s
            """,
            (user.tenant_id, invoice_id),
        ).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail="Invoice not found")

    (
        invoice_id,
        number,
        amount_cents,
        balance_cents,
        issued_date,
        due_date,
        po_reference,
        status,
        synced_at,
        qbo_id,
        customer_id,
        customer_name,
        customer_terms,
        blocker,
        case_state,
    ) = row

    as_of = datetime.now(UTC).date()
    overdue, bucket = _row_bucket(amount_cents, balance_cents, issued_date, due_date, as_of)

    created_at = datetime.combine(issued_date, time.min, tzinfo=UTC)
    timeline = [
        {
            "at": created_at.isoformat(),
            "kind": "created",
            "summary": f"Invoice {number} created in QuickBooks",
            "ref": qbo_id,
        },
        {
            "at": synced_at.isoformat(),
            "kind": "synced",
            "summary": "Synced from QuickBooks",
            "ref": qbo_id,
        },
    ]

    return {
        "id": str(invoice_id),
        "number": number,
        "amount_cents": amount_cents,
        "balance_cents": balance_cents,
        "issued_date": issued_date.isoformat(),
        "due_date": due_date.isoformat(),
        "po_reference": po_reference,
        "status": status,
        "days_overdue": overdue,
        "bucket": bucket,
        "blocker": blocker,
        "case_state": case_state,
        "customer": {
            "id": str(customer_id),
            "name": customer_name,
            "terms": customer_terms,
        },
        "timeline": timeline,
    }
