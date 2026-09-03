"""Draft generation pipeline (#51; planning pack §12, golden rule 3).

`draft_email` builds a facts dict from rows, has `Task.DRAFT` write an email
AROUND those facts (one template section per blocker type), runs the
grounding checker, and only a draft with zero violations reaches the queue:
outbound `communications` row + `transition(DRAFT_READY)` → AWAITING_APPROVAL.
Violations → one retry with them fed back → still failing → ESCALATE.
Every run writes `agent_runs`.

Money is formatted exactly once, by `format_usd`; the facts block and the
checker see the same string. The draft is stored as
"Subject: <subject>\n\n<body>" in `communications.draft_body` — the schema
has no subject column and one text field is what the approval UI edits.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from ..ai.llm import LLMSchemaError, Task, complete, load_prompt, model_for
from ..audit import audit
from ..queue import Job
from .diagnose import MODEL_COST_CENTS_PER_MTOK, _cost_cents
from .grounding import GroundingResult, check
from .state import Actor, Event, transition

AGENT = Actor("agent")
DRAFT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"subject": {"type": "string"}, "body": {"type": "string"}},
    "required": ["subject", "body"],
    "additionalProperties": False,
}


def format_usd(cents: int) -> str:
    """The one cents → display conversion on the backend."""
    sign = "-" if cents < 0 else ""
    dollars, rem = divmod(abs(cents), 100)
    return f"{sign}${dollars:,}.{rem:02d}"


def _facts(conn: psycopg.Connection[Any], case_id: UUID) -> dict[str, Any] | None:
    row = conn.execute(
        """
        select cc.state, cc.blocker_type, cc.evidence, i.number, i.balance_cents, i.due_date,
               i.po_reference, c.name
        from collection_cases cc
        join invoices i on i.id = cc.invoice_id
        join customers c on c.id = i.customer_id
        where cc.id = %s
        """,
        (case_id,),
    ).fetchone()
    if row is None:
        raise LookupError(f"collection case {case_id} not found")
    state, blocker, evidence, number, balance_cents, due_date, po_reference, customer = row
    if state != "DIAGNOSING" or blocker is None:
        return None
    return {
        "invoice_number": number,
        "amount_cents": balance_cents,
        "amount": format_usd(balance_cents),
        "due_date": due_date,
        "due_date_text": due_date.strftime("%B %-d, %Y"),
        "days_overdue": (datetime.now(UTC).date() - due_date).days,
        "customer_name": customer,
        "blocker_type": blocker,
        "po_reference": po_reference,
        "blocker_notes": [ref.get("note", "") for ref in evidence],
    }


def _system_prompt(template: str, blocker: str) -> str:
    """Preamble + the `## <blocker>` section; other sections stay out of the prompt."""
    preamble, *sections = template.split("\n## ")
    for section in sections:
        name, _, body = section.partition("\n")
        if name.strip() == blocker:
            return f"{preamble.rstrip()}\n\n## {name.strip()}\n{body.strip()}\n"
    raise LookupError(f"draft_v1 has no section for blocker {blocker!r}")


def _facts_block(facts: dict[str, Any]) -> str:
    lines = [
        f"- {k}: {v.isoformat() if hasattr(v, 'isoformat') else v}"
        for k, v in facts.items()
        if k not in ("amount_cents", "blocker_notes") and v is not None
    ]
    if facts["blocker_notes"]:
        lines.append("- diagnosis notes: " + "; ".join(n for n in facts["blocker_notes"] if n))
    return "\n".join(lines)


def _feedback(result: GroundingResult) -> str:
    return "\n".join(f"- {v.kind} {v.token!r} is not one of the facts" for v in result.violations)


def draft_email(conn: psycopg.Connection[Any], job: Job) -> None:
    case_id = UUID(str(job.payload["case_id"]))
    tenant_id = job.tenant_id
    facts = _facts(conn, case_id)
    if facts is None:
        return  # not diagnosed, or moved on while queued

    started = datetime.now(UTC)
    prompt = load_prompt("draft_v1")
    system = _system_prompt(prompt.system, facts["blocker_type"])
    user = "## Facts — use these exactly\n" + _facts_block(facts)

    tokens_in = tokens_out = 0
    model = model_for(Task.DRAFT)
    draft: str | None = None
    grounding = GroundingResult()
    error: str | None = None
    for attempt in range(2):
        try:
            result = complete(
                Task.DRAFT,
                system=system,
                user=user,
                json_schema=DRAFT_SCHEMA,
                prompt_version=prompt.version,
            )
        except LLMSchemaError as exc:
            tokens_in += exc.tokens_in
            tokens_out += exc.tokens_out
            error = f"attempt {attempt + 1}: {exc}"
            continue
        tokens_in += result.tokens_in
        tokens_out += result.tokens_out
        model = result.model
        assert result.json is not None
        draft = f"Subject: {result.json['subject']}\n\n{result.json['body']}"
        grounding = check(draft, facts)
        if grounding.ok:
            break
        user += "\n\n## Your previous draft was rejected — these are NOT facts\n" + _feedback(
            grounding
        )

    ok = draft is not None and grounding.ok
    violations = [
        {"kind": v.kind, "token": v.token, "position": v.position} for v in grounding.violations
    ]
    run_row = conn.execute(
        """
        insert into agent_runs (tenant_id, case_id, trigger, model, prompt_version,
                                tokens_in, tokens_out, cost_estimate_cents, action,
                                external_result, started_at, finished_at)
        values (%s, %s, 'schedule', %s, %s, %s, %s, %s, %s, %s, %s, now())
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
            "draft" if ok else "escalate",
            Jsonb(
                {
                    "violations": violations,
                    "error": error,
                    "cost_known": model in MODEL_COST_CENTS_PER_MTOK,
                }
            ),
            started,
        ),
    ).fetchone()
    assert run_row is not None
    run_id: UUID = run_row[0]

    if not ok:
        audit(
            conn,
            "agent",
            None,
            "draft_rejected",
            "collection_case",
            case_id,
            after={"violations": violations, "error": error},
            agent_run_id=run_id,
        )
        transition(conn, case_id, Event.ESCALATE, actor=AGENT, agent_run_id=run_id)
        return

    comm = conn.execute(
        """
        insert into communications (tenant_id, case_id, direction, draft_body)
        values (%s, %s, 'outbound', %s)
        returning id
        """,
        (tenant_id, case_id, draft),
    ).fetchone()
    assert comm is not None
    audit(
        conn,
        "agent",
        None,
        "draft_created",
        "communication",
        comm[0],
        after={"case_id": str(case_id), "chars": len(draft or "")},
        agent_run_id=run_id,
    )
    transition(conn, case_id, Event.DRAFT_READY, actor=AGENT, agent_run_id=run_id)
