"""Classify an inbound reply, persist the result, and queue deterministic routing."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from ..audit import audit
from ..queue import Job, enqueue
from .llm import LLMSchemaError, Task, complete, load_prompt, model_for, quote_untrusted

CLASSIFICATION_LABELS: tuple[str, ...] = (
    "PAYMENT_CONFIRMED",
    "PAYMENT_SCHEDULED",
    "REQUEST_FOR_DOCUMENT",
    "DISPUTE",
    "WRONG_CONTACT",
    "NEEDS_APPROVAL",
    "REFUSAL_TO_PAY",
    "PAYMENT_PROBLEM",
    "GENERAL_QUERY",
    "OUT_OF_OFFICE",
    "UNKNOWN",
)

CLASSIFICATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "label": {"type": "string", "enum": list(CLASSIFICATION_LABELS)},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "extracted": {
            "type": "object",
            "properties": {
                "promised_date": {"type": "string"},
                "promised_amount_cents": {"type": "integer"},
            },
            "additionalProperties": False,
        },
    },
    "required": ["label", "confidence", "extracted"],
    "additionalProperties": False,
}

_WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}
_RELATIVE_PROMISE_DATE = re.compile(
    r"\b(?:(?:by|on)\s+(?:the\s+|next\s+)?|next\s+)"
    r"(?P<weekday>monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE,
)


def _relative_promise_date(reply_body: str, received_at: datetime) -> str | None:
    """Resolve one explicit weekday deadline relative to the received date.

    This is deliberately deterministic: the customer supplied the weekday and
    the communication row supplies the reference date. It does not infer a
    missing date from the invoice or ask the model to invent one.
    """

    match = _RELATIVE_PROMISE_DATE.search(reply_body)
    if match is None:
        return None

    received_date = received_at.astimezone(UTC).date()
    target_weekday = _WEEKDAYS[match["weekday"].lower()]
    days_ahead = (target_weekday - received_date.weekday()) % 7
    # A promise dated today is not actionable as a future promise. Treat a
    # same-day weekday as the next occurrence; record_promise validates it
    # against its own current UTC date before persisting it.
    if days_ahead == 0:
        days_ahead = 7
    return (received_date + timedelta(days=days_ahead)).isoformat()


def _complete_promise_extraction(
    reply_body: str, received_at: datetime, extracted: dict[str, object]
) -> dict[str, object]:
    """Fill only a missing/non-ISO promise date from explicit weekday text."""

    raw_date = extracted.get("promised_date")
    if isinstance(raw_date, str):
        try:
            date.fromisoformat(raw_date)
        except ValueError:
            pass
        else:
            return extracted

    relative_date = _relative_promise_date(reply_body, received_at)
    if relative_date is None:
        return extracted
    return {**extracted, "promised_date": relative_date}


def classify_reply(conn: psycopg.Connection[Any], job: Job) -> None:
    """Classify one stored inbound communication without applying the label."""

    tenant_id = job.tenant_id
    case_id = UUID(str(job.payload["case_id"]))
    communication_id = UUID(str(job.payload["communication_id"]))
    row = conn.execute(
        """
        select sent_body, classification, occurred_at
        from communications
        where id = %s and case_id = %s and direction = 'inbound'
        """,
        (communication_id, case_id),
    ).fetchone()
    if row is None:
        raise LookupError(f"inbound communication {communication_id} not found")
    reply_body, existing_classification, received_at = row
    if existing_classification is not None:
        return
    if reply_body is None:
        reply_body = ""
    assert isinstance(reply_body, str)
    assert isinstance(received_at, datetime)

    started = datetime.now(UTC)
    prompt = load_prompt("classify_v2")
    user = quote_untrusted(reply_body)
    tokens_in = tokens_out = 0
    model = model_for(Task.CLASSIFY)
    output: dict[str, Any] | None = None
    error: str | None = None

    for attempt in range(2):
        try:
            result = complete(
                Task.CLASSIFY,
                system=prompt.system,
                user=user,
                json_schema=CLASSIFICATION_SCHEMA,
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
        confidence = float(result.json["confidence"])
        if not (0 <= confidence <= 1):
            error = f"attempt {attempt + 1}: confidence {confidence!r} is outside 0..1"
            continue
        output = result.json
        break

    if output is None:
        label = "UNKNOWN"
        confidence = 0.0
        extracted: dict[str, object] = {}
    else:
        label = str(output["label"])
        confidence = float(output["confidence"])
        extracted = dict(output["extracted"])
        if label == "PAYMENT_SCHEDULED":
            extracted = _complete_promise_extraction(reply_body, received_at, extracted)

    external_result = {
        "communication_id": str(communication_id),
        "label": label,
        "confidence": confidence,
        "extracted": extracted,
        "error": error,
    }
    run_row = conn.execute(
        """
        insert into agent_runs (tenant_id, case_id, trigger, model, prompt_version,
                                tokens_in, tokens_out, action, confidence, external_result,
                                started_at, finished_at)
        values (%s, %s, 'reply_webhook', %s, %s, %s, %s, 'classify', %s, %s, %s, now())
        returning id
        """,
        (
            tenant_id,
            case_id,
            model,
            prompt.version,
            tokens_in,
            tokens_out,
            confidence,
            Jsonb(external_result),
            started,
        ),
    ).fetchone()
    assert run_row is not None
    run_id: UUID = run_row[0]

    conn.execute(
        """
        update communications
        set classification = %s, classification_confidence = %s
        where id = %s and case_id = %s and direction = 'inbound'
        """,
        (label, confidence, communication_id, case_id),
    )
    audit(
        conn,
        "agent",
        None,
        "reply_classified",
        "communication",
        communication_id,
        before={"classification": None, "classification_confidence": None},
        after={"classification": label, "classification_confidence": confidence},
        agent_run_id=run_id,
    )
    enqueue(
        conn,
        "route_reply",
        {
            "communication_id": str(communication_id),
            "label": label,
            "confidence": confidence,
            "extracted": extracted,
        },
        tenant_id,
    )
