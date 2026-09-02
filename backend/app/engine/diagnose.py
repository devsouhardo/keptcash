"""Blocker diagnosis, rule-based half (#48; planning pack §2.2, §6.4).

`diagnose_case` computes deterministic features from rows, walks `RULES`
(first match wins), writes the blocker + evidence refs on the case and a
heuristic `risk_scores` row, then queues `draft_email`. When no rule fires
the case is handed to the LLM half (#49) via a `diagnose_case_llm` job.
No LLM is called here.

Evidence refs `{entity, id, field, note}` must point at real rows; a ref
whose id does not exist fails the run (`EvidenceError`) before anything is
written.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from ..audit import audit
from ..queue import Job, enqueue

Features = dict[str, Any]
Evidence = list[dict[str, str]]

# How far past the customer's usual delay still reads as "they just forgot".
FORGETFULNESS_SLACK_DAYS = 7
# A dispute-prone customer going overdue again within this window is likely
# disputing again rather than ignoring us.
FRESH_OVERDUE_DAYS = 30

_EVIDENCE_TABLES = {
    "invoice": "invoices",
    "customer": "customers",
    "contact": "contacts",
    "dispute": "disputes",
    "payment": "payments",
    "communication": "communications",
}


class EvidenceError(Exception):
    """An evidence ref points at a row that does not exist."""


@dataclass(frozen=True)
class Rule:
    predicate: Callable[[Features], bool]
    blocker_type: str
    confidence: float
    evidence: Callable[[Features], Evidence]


def _features(conn: psycopg.Connection[Any], case_id: UUID) -> Features:
    row = conn.execute(
        """
        select cc.state, i.id, i.customer_id, i.po_reference, i.due_date,
               (select ct.id from contacts ct
                 where ct.customer_id = i.customer_id and ct.is_billing
                   and ct.bounced_at is not null
                 order by ct.bounced_at desc limit 1)                      as bounced_contact_id,
               (select array_agg(d.id order by d.flagged_at desc)
                  from disputes d
                  join collection_cases dc on dc.id = d.case_id
                  join invoices di on di.id = dc.invoice_id
                 where di.customer_id = i.customer_id and dc.id <> cc.id) as dispute_ids,
               (select count(*) from disputes d
                  join collection_cases dc on dc.id = d.case_id
                  join invoices di on di.id = dc.invoice_id
                 where di.customer_id = i.customer_id and d.resolution is null) as open_disputes,
               (select avg(p.received_date - pi.due_date)
                  from payments p join invoices pi on pi.id = p.matched_invoice_id
                 where pi.customer_id = i.customer_id)                    as avg_delay,
               (select count(*) from payments p join invoices pi on pi.id = p.matched_invoice_id
                 where pi.customer_id = i.customer_id)                    as paid_count
        from collection_cases cc
        join invoices i on i.id = cc.invoice_id
        where cc.id = %s
        """,
        (case_id,),
    ).fetchone()
    if row is None:
        raise LookupError(f"collection case {case_id} not found")
    (
        state,
        invoice_id,
        customer_id,
        po_reference,
        due_date,
        bounced_contact_id,
        dispute_ids,
        open_disputes,
        avg_delay,
        paid_count,
    ) = row
    return {
        "state": state,
        "invoice_id": str(invoice_id),
        "customer_id": str(customer_id),
        "po_reference_missing": po_reference is None,
        "days_overdue": (datetime.now(UTC).date() - due_date).days,
        "bounced_contact_id": str(bounced_contact_id) if bounced_contact_id else None,
        "dispute_ids": [str(d) for d in dispute_ids or []],
        "dispute_count": len(dispute_ids or []),
        "open_disputes": open_disputes,
        "avg_payment_delay_days": float(avg_delay) if avg_delay is not None else None,
        "paid_invoice_count": paid_count,
    }


def _within_usual_delay(f: Features) -> bool:
    avg = f["avg_payment_delay_days"]
    return (
        avg is not None
        and f["dispute_count"] == 0
        and f["days_overdue"] <= avg + FORGETFULNESS_SLACK_DAYS
    )


# Ordered; first match wins. Keep it a list of tuples-with-names, not an engine.
RULES: list[Rule] = [
    Rule(
        predicate=lambda f: f["po_reference_missing"],
        blocker_type="missing_po",
        confidence=0.9,
        evidence=lambda f: [
            {
                "entity": "invoice",
                "id": f["invoice_id"],
                "field": "po_reference",
                "note": "invoice carries no PO reference",
            }
        ],
    ),
    Rule(
        predicate=lambda f: f["bounced_contact_id"] is not None,
        blocker_type="wrong_contact",
        confidence=0.9,
        evidence=lambda f: [
            {
                "entity": "contact",
                "id": f["bounced_contact_id"],
                "field": "bounced_at",
                "note": "billing contact's email bounced",
            }
        ],
    ),
    Rule(
        predicate=lambda f: f["dispute_count"] > 0 and f["days_overdue"] <= FRESH_OVERDUE_DAYS,
        blocker_type="billing_error",
        confidence=0.7,
        evidence=lambda f: [
            {
                "entity": "dispute",
                "id": dispute_id,
                "field": "reason_claimed",
                "note": "customer disputed a previous invoice",
            }
            for dispute_id in f["dispute_ids"]
        ],
    ),
    Rule(
        predicate=_within_usual_delay,
        blocker_type="forgetfulness",
        confidence=0.8,
        evidence=lambda f: [
            {
                "entity": "invoice",
                "id": f["invoice_id"],
                "field": "due_date",
                "note": f"{f['days_overdue']} days overdue",
            },
            {
                "entity": "customer",
                "id": f["customer_id"],
                "field": "payment_history",
                "note": (
                    f"usually pays {f['avg_payment_delay_days']:.0f} days late "
                    f"over {f['paid_invoice_count']} invoices, no disputes"
                ),
            },
        ],
    ),
]


def _risk_score(f: Features) -> float:
    """Cheap 0..1 'probability of trouble' from the same features (§18: heuristic
    until outcome data trains a real model)."""
    score = 0.3 * min(f["days_overdue"] / 90, 1)
    score += 0.2 * f["po_reference_missing"]
    score += 0.3 * (f["bounced_contact_id"] is not None)
    score += 0.2 * (f["dispute_count"] > 0)
    return round(min(score, 1.0), 3)


def validate_evidence(conn: psycopg.Connection[Any], evidence: Evidence) -> None:
    for ref in evidence:
        table = _EVIDENCE_TABLES.get(ref["entity"])
        if table is None:
            raise EvidenceError(f"unknown evidence entity {ref['entity']!r}")
        found = conn.execute(f"select 1 from {table} where id = %s", (ref["id"],)).fetchone()
        if found is None:
            raise EvidenceError(f"{ref['entity']} {ref['id']} does not exist")


def diagnose_case(conn: psycopg.Connection[Any], job: Job) -> None:
    case_id = UUID(str(job.payload["case_id"]))
    features = _features(conn, case_id)
    if features["state"] != "DIAGNOSING":
        return  # closed or escalated while queued; nothing to diagnose

    tenant_id = job.tenant_id
    conn.execute(
        """
        insert into risk_scores (tenant_id, invoice_id, case_id, score, method, features)
        values (%s, %s, %s, %s, 'heuristic', %s)
        """,
        (tenant_id, features["invoice_id"], case_id, _risk_score(features), Jsonb(features)),
    )

    rule = next((r for r in RULES if r.predicate(features)), None)
    if rule is None:
        enqueue(conn, "diagnose_case_llm", {"case_id": str(case_id)}, tenant_id)
        return

    evidence = rule.evidence(features)
    validate_evidence(conn, evidence)
    conn.execute(
        """
        update collection_cases
        set blocker_type = %s, blocker_confidence = %s, evidence = %s
        where id = %s
        """,
        (rule.blocker_type, rule.confidence, Jsonb(evidence), case_id),
    )
    audit(
        conn,
        "system",
        None,
        "case_diagnosed",
        "collection_case",
        case_id,
        after={
            "blocker_type": rule.blocker_type,
            "blocker_confidence": rule.confidence,
            "evidence": evidence,
            "method": "rule",
        },
    )
    enqueue(conn, "draft_email", {"case_id": str(case_id)}, tenant_id)
