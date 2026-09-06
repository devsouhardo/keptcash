"""The per-case communications thread (API §9, planning pack §5): outbound
drafts/sends and inbound replies, in order, with the case's attachments.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from ..auth import CurrentUser, current_user
from ..tenancy import tenant_connection

router = APIRouter()


def _serialize(row: tuple[Any, ...]) -> dict[str, object]:
    (
        comm_id,
        direction,
        gmail_message_id,
        draft_body,
        sent_body,
        classification,
        classification_confidence,
        reject_reason,
        bounced_at,
        occurred_at,
    ) = row
    edited = (
        direction == "outbound"
        and sent_body is not None
        and draft_body is not None
        and sent_body != draft_body
    )
    return {
        "id": str(comm_id),
        "direction": direction,
        "gmail_message_id": gmail_message_id,
        "draft_body": draft_body,
        "sent_body": sent_body,
        "classification": classification,
        "classification_confidence": classification_confidence,
        "reject_reason": reject_reason,
        "bounced_at": bounced_at.isoformat() if bounced_at else None,
        "occurred_at": occurred_at.isoformat(),
        "edited": edited,
    }


@router.get("/communications")
def list_communications(
    case_id: UUID,
    user: CurrentUser = Depends(current_user),  # noqa: B008
) -> dict[str, object]:
    """The thread for one case, oldest first, plus its attachment metadata.

    A foreign tenant's case id 404s (never 403 — existence must not leak).
    """

    with tenant_connection(user.tenant_id) as conn:
        case = conn.execute(
            "select id from collection_cases where tenant_id = %s and id = %s",
            (user.tenant_id, case_id),
        ).fetchone()
        if case is None:
            raise HTTPException(status_code=404, detail="Case not found")

        rows = conn.execute(
            """
            select id, direction, gmail_message_id, draft_body, sent_body,
                   classification, classification_confidence, reject_reason,
                   bounced_at, occurred_at
            from communications
            where tenant_id = %s and case_id = %s
            order by occurred_at asc, id asc
            """,
            (user.tenant_id, case_id),
        ).fetchall()

        attachments = conn.execute(
            """
            select id, filename, doc_type, created_at
            from documents
            where tenant_id = %s and case_id = %s and source = 'email_attachment'
            order by created_at asc, id asc
            """,
            (user.tenant_id, case_id),
        ).fetchall()

    return {
        "case_id": str(case_id),
        "items": [_serialize(row) for row in rows],
        "attachments": [
            {
                "id": str(doc_id),
                "filename": filename,
                "doc_type": doc_type,
                "created_at": created_at.isoformat(),
            }
            for doc_id, filename, doc_type, created_at in attachments
        ],
    }
