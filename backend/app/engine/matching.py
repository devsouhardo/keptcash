"""Payment matching (#31): exact match auto, EVERYTHING else waits for a human.

A synced payment (`payments.matched_invoice_id is null`) is matched
automatically only when there is no room for judgement:

(a) QBO's own linkage (`payload.LinkedTxn`, mirrored by qbo_sync) names exactly
    one invoice — reconciliation ground truth, so it wins even when the amount
    differs from the balance (a credit memo covered the rest); or
(b) the amount equals the balance of exactly ONE open invoice of that customer.

Zero or several candidates, partial amounts, unknown customer: the payment is
left untouched for the unmatched queue (#59). `apply_match` is the single
place a match is applied; the exact path and the human path both use it.

# ponytail: exact-only; confidence-scored matching is the upgrade path
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from ..audit import audit
from ..queue import Job
from .promises import mark_promise_kept
from .state import SYSTEM, Actor, Event, transition


def apply_match(
    conn: psycopg.Connection[Any],
    payment_id: UUID,
    invoice_id: UUID,
    *,
    matched_by: str,
    actor: Actor,
    settle: bool = False,
    idempotency_key: str | None = None,
) -> int:
    """Match `payment_id` to `invoice_id` and run every downstream effect.

    The invoice balance drops by the payment amount (or to zero when `settle`
    is set — the QBO-linked path, where the linkage, not the amount, is the
    fact). When the balance reaches zero the case's open promise is kept and
    the case moves PAID → CLOSED. Returns the new balance. Runs inside the
    caller's tenant-scoped transaction; the payment row is locked so two
    workers cannot apply the same payment twice. `idempotency_key` (human
    path) is recorded on the audit row so a replayed request can be answered
    from it.
    """

    payment = conn.execute(
        """
        select amount_cents, matched_invoice_id
        from payments
        where id = %s
        for update
        """,
        (payment_id,),
    ).fetchone()
    if payment is None:
        raise LookupError(f"payment {payment_id} not found")
    amount_cents, already = payment
    if already is not None:
        raise ValueError(f"payment {payment_id} is already matched")

    invoice = conn.execute(
        "select balance_cents from invoices where id = %s for update", (invoice_id,)
    ).fetchone()
    if invoice is None:
        raise LookupError(f"invoice {invoice_id} not found")
    balance_cents: int = invoice[0]

    new_balance = 0 if settle else max(balance_cents - amount_cents, 0)
    conn.execute(
        "update invoices set balance_cents = %s where id = %s", (new_balance, invoice_id)
    )
    conn.execute(
        "update payments set matched_invoice_id = %s, matched_by = %s where id = %s",
        (invoice_id, matched_by, payment_id),
    )
    audit(
        conn,
        actor.type,
        actor.id,
        "payment_matched",
        "payment",
        payment_id,
        before={"matched_invoice_id": None, "balance_cents": balance_cents},
        after={
            "matched_invoice_id": str(invoice_id),
            "matched_by": matched_by,
            "amount_cents": amount_cents,
            "balance_cents": new_balance,
            "idempotency_key": idempotency_key,
        },
    )

    if new_balance == 0:
        case = conn.execute(
            "select id, state from collection_cases where invoice_id = %s", (invoice_id,)
        ).fetchone()
        if case is not None:
            case_id, state = case
            mark_promise_kept(conn, case_id)
            if state != "CLOSED":
                transition(conn, case_id, Event.PAID, actor=actor)
    return new_balance


def _linked_invoice(
    conn: psycopg.Connection[Any], tenant_id: UUID, payload: dict[str, Any]
) -> UUID | None:
    """The one invoice QBO says this payment settles, or None if not exactly one."""

    linked = payload.get("LinkedTxn")
    if not isinstance(linked, list):
        return None
    qbo_ids = {
        str(txn["TxnId"])
        for txn in linked
        if isinstance(txn, dict) and txn.get("TxnType") == "Invoice" and "TxnId" in txn
    }
    if len(qbo_ids) != 1:
        return None
    row = conn.execute(
        "select id from invoices where tenant_id = %s and qbo_id = %s",
        (tenant_id, qbo_ids.pop()),
    ).fetchone()
    return row[0] if row is not None else None


def _exact_candidate(
    conn: psycopg.Connection[Any], tenant_id: UUID, customer_id: UUID, amount_cents: int
) -> UUID | None:
    """The single open invoice of this customer whose balance equals the amount."""

    rows = conn.execute(
        """
        select id
        from invoices
        where tenant_id = %s and customer_id = %s and balance_cents = %s
        limit 2
        """,
        (tenant_id, customer_id, amount_cents),
    ).fetchall()
    return rows[0][0] if len(rows) == 1 else None


def match_payments(conn: psycopg.Connection[Any], job: Job) -> None:
    """Recurring job: auto-match every unmatched payment that has exactly one answer."""

    tenant_id = job.tenant_id
    payments = conn.execute(
        """
        select id, customer_id, amount_cents, payload
        from payments
        where tenant_id = %s and matched_invoice_id is null
        order by received_date, id
        """,
        (tenant_id,),
    ).fetchall()

    for payment_id, customer_id, amount_cents, payload in payments:
        linked = _linked_invoice(conn, tenant_id, payload)
        if linked is not None:
            apply_match(conn, payment_id, linked, matched_by="exact", actor=SYSTEM, settle=True)
            continue
        if customer_id is None or amount_cents <= 0:
            continue
        candidate = _exact_candidate(conn, tenant_id, customer_id, amount_cents)
        if candidate is not None:
            apply_match(conn, payment_id, candidate, matched_by="exact", actor=SYSTEM)
