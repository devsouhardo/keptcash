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
from .state import Actor, Event, transition

Features = dict[str, Any]
Evidence = list[dict[str, str]]
AGENT = Actor("agent")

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
    "document": "documents",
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


# ---------------------------------------------------------------- LLM half (#49)

BLOCKER_TYPES = (
    "missing_po",
    "billing_error",
    "approval_stuck",
    "cashflow",
    "forgetfulness",
    "wrong_contact",
)
DIAGNOSIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "blocker_type": {"type": "string", "enum": list(BLOCKER_TYPES)},
        "confidence": {"type": "number"},
        "rationale": {"type": "string"},
        "evidence_wanted": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["blocker_type", "confidence", "rationale", "evidence_wanted"],
    "additionalProperties": False,
}
DEFAULT_CONFIDENCE_FLOOR = 0.6
RECENT_COMMUNICATIONS = 5
# Cents per 1M tokens (input, output); unknown models cost 0 and are flagged in
# the run's external_result so nobody mistakes 0 for free.
MODEL_COST_CENTS_PER_MTOK: dict[str, tuple[int, int]] = {
    # Gemini list prices, paid tier, standard, ≤200k context (ai.google.dev/gemini-api/docs/pricing)
    "gemini-3.8-flash": (75, 375),
    "gemini-3.7-flash": (75, 375),
    "gemini-3.5-flash-lite": (30, 250),
    "gemini-3.1-flash-lite": (25, 150),
    "gemini-2.5-flash": (30, 250),
    "gemini-2.5-flash-lite": (10, 40),
}

# Which row a feature name points at when the model cites it as evidence.
_FEATURE_EVIDENCE: dict[str, Callable[[Features], dict[str, str]]] = {
    "days_overdue": lambda f: {
        "entity": "invoice",
        "id": f["invoice_id"],
        "field": "due_date",
        "note": f"{f['days_overdue']} days overdue",
    },
    "po_reference_missing": lambda f: {
        "entity": "invoice",
        "id": f["invoice_id"],
        "field": "po_reference",
        "note": "PO reference " + ("missing" if f["po_reference_missing"] else "present"),
    },
    "bounced_contact_id": lambda f: {
        "entity": "contact",
        "id": f["bounced_contact_id"],
        "field": "bounced_at",
        "note": "billing contact's email bounced",
    },
    "avg_payment_delay_days": lambda f: {
        "entity": "customer",
        "id": f["customer_id"],
        "field": "payment_history",
        "note": f"usually pays {f['avg_payment_delay_days']:.0f} days late",
    },
    "dispute_count": lambda f: {
        "entity": "customer",
        "id": f["customer_id"],
        "field": "disputes",
        "note": f"{f['dispute_count']} prior disputes",
    },
}


def _evidence_from_features(features: Features, wanted: list[str]) -> Evidence:
    """Evidence refs are built from feature names the model cited — never from
    ids or text the model produced — and only where the feature has a value."""
    refs: Evidence = []
    for name in wanted:
        builder = _FEATURE_EVIDENCE.get(name)
        if builder is None or features.get(name) in (None, 0, False, []):
            continue
        refs.append(builder(features))
    if not refs:  # always cite at least the invoice's lateness
        refs.append(_FEATURE_EVIDENCE["days_overdue"](features))
    return refs


def _cost_cents(model: str, tokens_in: int, tokens_out: int) -> int:
    rate_in, rate_out = MODEL_COST_CENTS_PER_MTOK.get(model, (0, 0))
    return -(-(tokens_in * rate_in + tokens_out * rate_out) // 1_000_000)  # ceil


def _recent_communications(conn: psycopg.Connection[Any], case_id: UUID) -> list[str]:
    rows = conn.execute(
        """
        select content from documents
        where case_id = %s and source in ('email_body', 'email_attachment')
        order by created_at desc limit %s
        """,
        (case_id, RECENT_COMMUNICATIONS),
    ).fetchall()
    return [row[0] for row in rows]


def _facts_block(features: Features) -> str:
    shown = {k: v for k, v in features.items() if k not in ("state", "invoice_id", "customer_id")}
    return "\n".join(f"- {k}: {v}" for k, v in shown.items())


def diagnose_case_llm(conn: psycopg.Connection[Any], job: Job) -> None:
    from ..ai.llm import (
        LLMResult,
        LLMSchemaError,
        Task,
        complete,
        load_prompt,
        model_for,
        quote_untrusted,
    )
    from ..ai.retrieve import case_query, retrieve_evidence

    case_id = UUID(str(job.payload["case_id"]))
    tenant_id = job.tenant_id
    features = _features(conn, case_id)
    if features["state"] != "DIAGNOSING":
        return

    started = datetime.now(UTC)
    communications = _recent_communications(conn, case_id)
    prompt = load_prompt("diagnosis_v1")
    user = "## Facts (from the ledger)\n" + _facts_block(features)
    if communications:
        user += "\n\n## Recent customer communications\n" + "\n\n".join(
            quote_untrusted(body) for body in communications
        )
    else:
        user += "\n\n## Recent customer communications\n(none on file)"
    # Retrieved document chunks (#62): untrusted data like the emails; each one
    # used is cited below. Empty without OPENAI_API_KEY or when nothing matches.
    chunks = retrieve_evidence(
        conn, tenant_id, case_query(conn, case_id), UUID(features["customer_id"])
    )
    if chunks:
        user += "\n\n## Related documents (retrieved)\n" + "\n\n".join(
            quote_untrusted(c.chunk) for c in chunks
        )

    # One retry on malformed output; both attempts are billed, so both are summed.
    tokens_in = tokens_out = 0
    result: LLMResult | None = None
    error: str | None = None
    for attempt in range(2):
        try:
            result = complete(
                Task.DIAGNOSIS,
                system=prompt.system,
                user=user,
                json_schema=DIAGNOSIS_SCHEMA,
                prompt_version=prompt.version,
            )
            tokens_in += result.tokens_in
            tokens_out += result.tokens_out
            break
        except LLMSchemaError as exc:
            error = f"attempt {attempt + 1}: {exc}"
            tokens_in += exc.tokens_in
            tokens_out += exc.tokens_out

    model = result.model if result is not None else model_for(Task.DIAGNOSIS)
    output = result.json if result is not None else None
    floor = _confidence_floor(conn, tenant_id)
    confidence = float(output["confidence"]) if output else None
    # Out-of-range or NaN confidence must fail closed: `not (0 <= c <= 1)` is
    # True for NaN, where a bare `c < floor` would be False and let it through.
    escalate = (
        output is None
        or confidence is None
        or not (0 <= confidence <= 1)
        or confidence < floor
    )
    action = "escalate" if escalate else "diagnose"

    run_row = conn.execute(
        """
        insert into agent_runs (tenant_id, case_id, trigger, model, prompt_version,
                                tokens_in, tokens_out, cost_estimate_cents, action,
                                confidence, external_result, started_at, finished_at)
        values (%s, %s, 'schedule', %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
        returning id
        """,
        (
            tenant_id,
            case_id,
            model,
            prompt.version,
            tokens_in,
            tokens_out,
            _cost_cents(model, tokens_in, tokens_out),
            action,
            confidence,
            Jsonb(
                {
                    **(output or {}),
                    "error": error,
                    "confidence_floor": floor,
                    "cost_known": model in MODEL_COST_CENTS_PER_MTOK,
                }
            ),
            started,
        ),
    ).fetchone()
    assert run_row is not None
    run_id: UUID = run_row[0]
    for seq, (tool, inp, out) in enumerate(
        (
            ("get_features", {"case_id": str(case_id)}, {"fields": sorted(features)}),
            ("get_communications", {"case_id": str(case_id)}, {"count": len(communications)}),
            (
                "llm_complete",
                {"task": "DIAGNOSIS", "model": model, "prompt_version": prompt.version},
                {"tokens_in": tokens_in, "tokens_out": tokens_out, "error": error},
            ),
        ),
        start=1,
    ):
        conn.execute(
            "insert into agent_actions (tenant_id, agent_run_id, seq, tool, input, output_summary)"
            " values (%s, %s, %s, %s, %s, %s)",
            (tenant_id, run_id, seq, tool, Jsonb(inp), Jsonb(out)),
        )

    if escalate:
        transition(conn, case_id, Event.ESCALATE, actor=AGENT, agent_run_id=run_id)
        return

    assert output is not None
    evidence = _evidence_from_features(features, list(output["evidence_wanted"]))
    evidence += [c.evidence_ref() for c in chunks]
    validate_evidence(conn, evidence)
    conn.execute(
        """
        update collection_cases
        set blocker_type = %s, blocker_confidence = %s, evidence = %s
        where id = %s
        """,
        (output["blocker_type"], confidence, Jsonb(evidence), case_id),
    )
    audit(
        conn,
        "agent",
        None,
        "case_diagnosed",
        "collection_case",
        case_id,
        after={
            "blocker_type": output["blocker_type"],
            "blocker_confidence": confidence,
            "evidence": evidence,
            "method": "llm",
        },
        agent_run_id=run_id,
    )
    enqueue(conn, "draft_email", {"case_id": str(case_id)}, tenant_id)


def _confidence_floor(conn: psycopg.Connection[Any], tenant_id: UUID) -> float:
    row = conn.execute("select settings from tenants where id = %s", (tenant_id,)).fetchone()
    value = (row[0] if row else {}).get("diagnosis_confidence_floor", DEFAULT_CONFIDENCE_FLOOR)
    return float(value)
