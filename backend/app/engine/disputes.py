"""Prepare dispute context, open the human queue, and record its outcome."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

import psycopg

from ..ai.llm import quote_untrusted
from ..ai.retrieve import case_query, retrieve_evidence
from ..audit import audit
from ..queue import Job
from .state import SYSTEM, Actor, Event, transition


def _iso(value: date | datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _case_facts(
    conn: psycopg.Connection[Any], tenant_id: UUID, case_id: UUID
) -> tuple[UUID, UUID, dict[str, object]]:
    row = conn.execute(
        """
        select cc.invoice_id, i.customer_id, i.number, i.amount_cents, i.balance_cents,
               i.issued_date, i.due_date, i.po_reference, i.status, c.terms
        from collection_cases cc
        join invoices i on i.id = cc.invoice_id and i.tenant_id = cc.tenant_id
        join customers c on c.id = i.customer_id and c.tenant_id = cc.tenant_id
        where cc.tenant_id = %s and cc.id = %s
        """,
        (tenant_id, case_id),
    ).fetchone()
    if row is None:
        raise LookupError(f"collection case {case_id} not found")

    (
        invoice_id,
        customer_id,
        invoice_number,
        amount_cents,
        balance_cents,
        issued_date,
        due_date,
        po_reference,
        status,
        customer_terms,
    ) = row

    po_row = conn.execute(
        """
        select id, po_number, amount_cents, issued_date, document_id
        from purchase_orders
        where tenant_id = %s and invoice_id = %s
        order by created_at desc, id desc
        limit 1
        """,
        (tenant_id, invoice_id),
    ).fetchone()
    purchase_order = (
        {
            "id": str(po_row[0]),
            "po_number": po_row[1],
            "amount_cents": po_row[2],
            "issued_date": _iso(po_row[3]),
            "document_id": str(po_row[4]) if po_row[4] else None,
        }
        if po_row is not None
        else None
    )

    contract_row = conn.execute(
        """
        select id, title, payment_terms, effective_date, end_date, document_id
        from contracts
        where tenant_id = %s and customer_id = %s
        order by created_at desc, id desc
        limit 1
        """,
        (tenant_id, customer_id),
    ).fetchone()
    contract = (
        {
            "id": str(contract_row[0]),
            "title": contract_row[1],
            "payment_terms": contract_row[2],
            "effective_date": _iso(contract_row[3]),
            "end_date": _iso(contract_row[4]),
            "document_id": str(contract_row[5]) if contract_row[5] else None,
        }
        if contract_row is not None
        else None
    )

    context: dict[str, object] = {
        "invoice": {
            "id": str(invoice_id),
            "number": invoice_number,
            "amount_cents": amount_cents,
            "balance_cents": balance_cents,
            "issued_date": _iso(issued_date),
            "due_date": _iso(due_date),
            "po_reference": po_reference,
            "status": status,
            "customer_terms": customer_terms,
        },
        "purchase_order": purchase_order,
        "contract": contract,
    }
    return invoice_id, customer_id, context


def _prior_communications(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    case_id: UUID,
    triggering_communication_id: UUID | None,
) -> list[dict[str, object]]:
    conditions = ["tenant_id = %s", "case_id = %s"]
    params: list[object] = [tenant_id, case_id]
    if triggering_communication_id is not None:
        conditions.append("id <> %s")
        params.append(triggering_communication_id)
    rows = conn.execute(
        f"""
        select id, direction, coalesce(sent_body, draft_body), occurred_at
        from communications
        where {' and '.join(conditions)}
        order by occurred_at, id
        """,
        params,
    ).fetchall()
    return [
        {
            "id": str(row[0]),
            "direction": row[1],
            "body": row[2],
            "occurred_at": _iso(row[3]),
        }
        for row in rows
    ]


def _prepared_context(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    case_id: UUID,
    reason_claimed: str,
    triggering_communication_id: UUID | None,
) -> dict[str, object]:
    _, customer_id, context = _case_facts(conn, tenant_id, case_id)
    context["side_by_side"] = {
        "claimed": {
            # The claim is customer-authored data. v1 stores it verbatim and
            # does not infer quantities, prices, terms, or validity from it.
            "text": reason_claimed,
            "quantity": None,
            "unit_price_cents": None,
            "terms": None,
        },
        "invoiced": {
            "quantity": None,
            "unit_price_cents": None,
            "terms": context["invoice"]["customer_terms"],  # type: ignore[index]
            "amount_cents": context["invoice"]["amount_cents"],  # type: ignore[index]
            "balance_cents": context["invoice"]["balance_cents"],  # type: ignore[index]
        },
    }
    context["prior_communications"] = _prior_communications(
        conn, tenant_id, case_id, triggering_communication_id
    )
    # Retrieved document chunks (#62) for the human resolving the dispute:
    # quoted as untrusted data, each cited as document evidence.
    chunks = retrieve_evidence(
        conn, tenant_id, f"{case_query(conn, case_id)} {reason_claimed}", customer_id
    )
    context["retrieved_documents"] = [
        {"document_id": str(c.document_id), "content": quote_untrusted(c.chunk)} for c in chunks
    ]
    context["evidence"] = [c.evidence_ref() for c in chunks]
    return context


def create_dispute(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    case_id: UUID,
    reason_claimed: str,
    *,
    actor: Actor,
    communication_id: UUID | None = None,
) -> tuple[UUID, str]:
    """Create a dispute row, capture prepared facts in audit, and transition it."""

    if not reason_claimed.strip():
        raise ValueError("reason_claimed must not be blank")
    context = _prepared_context(
        conn, tenant_id, case_id, reason_claimed, communication_id
    )
    row = conn.execute(
        """
        insert into disputes (tenant_id, case_id, reason_claimed)
        values (%s, %s, %s)
        returning id
        """,
        (tenant_id, case_id, reason_claimed),
    ).fetchone()
    assert row is not None
    dispute_id = row[0]
    next_state = transition(conn, case_id, Event.REPLY_DISPUTE, actor=actor)
    audit(
        conn,
        actor.type,
        actor.id,
        "dispute_flagged",
        "dispute",
        dispute_id,
        after={
            "case_id": str(case_id),
            "communication_id": str(communication_id) if communication_id else None,
            "reason_claimed": reason_claimed,
            "context": context,
        },
    )
    return dispute_id, next_state


def _triggering_communication(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    case_id: UUID,
    communication_id: UUID,
) -> str:
    row = conn.execute(
        """
        select case_id, direction, coalesce(sent_body, draft_body)
        from communications
        where tenant_id = %s and id = %s
        """,
        (tenant_id, communication_id),
    ).fetchone()
    if row is None or row[0] != case_id or row[1] != "inbound":
        raise LookupError(f"inbound communication {communication_id} not found")
    body = row[2]
    if not isinstance(body, str) or not body.strip():
        raise ValueError(f"inbound communication {communication_id} has no body")
    return body


def flag_dispute(conn: psycopg.Connection[Any], job: Job) -> None:
    """Consume the route-reply payload and open a human-owned dispute."""

    case_id = UUID(str(job.payload["case_id"]))
    communication_id = UUID(str(job.payload["communication_id"]))
    reason_claimed = _triggering_communication(
        conn, job.tenant_id, case_id, communication_id
    )
    create_dispute(
        conn,
        job.tenant_id,
        case_id,
        reason_claimed,
        actor=SYSTEM,
        communication_id=communication_id,
    )
