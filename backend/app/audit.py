"""Append-only audit log writes and tenant-scoped audit reads."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg.types.json import Jsonb

from .auth import CurrentUser, require_role
from .tenancy import tenant_connection


def audit(
    conn: psycopg.Connection[Any],
    actor_type: str,
    actor_id: UUID | None,
    action: str,
    entity_type: str,
    entity_id: UUID,
    before: Mapping[str, object] | None = None,
    after: Mapping[str, object] | None = None,
    agent_run_id: UUID | None = None,
) -> None:
    """Append one audit event within the caller's already-open transaction.

    The tenant is taken from the transaction's RLS setting, rather than from a
    caller-provided argument, so an event cannot accidentally be attributed to
    another tenant.  Errors deliberately propagate and abort the surrounding
    transaction.
    """

    conn.execute(
        """
        insert into audit_log
          (tenant_id, actor_type, actor_id, action, entity_type, entity_id,
           before, after, agent_run_id, "at")
        values (
            current_setting('app.tenant_id')::uuid, %s, %s, %s, %s, %s, %s, %s, %s,
            clock_timestamp()
        )
        """,
        (
            actor_type,
            actor_id,
            action,
            entity_type,
            entity_id,
            Jsonb(dict(before)) if before is not None else None,
            Jsonb(dict(after)) if after is not None else None,
            agent_run_id,
        ),
    )


def _encode_cursor(at: datetime, audit_id: int) -> str:
    value = json.dumps({"at": at.isoformat(), "id": audit_id}, separators=(",", ":"))
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, int]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded).decode())
        at = datetime.fromisoformat(value["at"])
        audit_id = int(value["id"])
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, UnicodeDecodeError,
            binascii.Error) as exc:
        raise HTTPException(status_code=400, detail="Invalid audit cursor") from exc
    if at.tzinfo is None or audit_id < 1:
        raise HTTPException(status_code=400, detail="Invalid audit cursor")
    return at, audit_id


def _serialize(row: tuple[object, ...]) -> dict[str, object]:
    (
        audit_id,
        actor_type,
        actor_id,
        action,
        entity_type,
        entity_id,
        before,
        after,
        agent_run_id,
        at,
    ) = row
    assert isinstance(at, datetime)
    return {
        "id": audit_id,
        "actor_type": actor_type,
        "actor_id": str(actor_id) if actor_id is not None else None,
        "action": action,
        "entity_type": entity_type,
        "entity_id": str(entity_id),
        "before": before,
        "after": after,
        "agent_run_id": str(agent_run_id) if agent_run_id is not None else None,
        "at": at.isoformat(),
    }


router = APIRouter()


@router.get("/audit")
def list_audit(
    entity_type: str | None = None,
    entity_id: UUID | None = None,
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    user: CurrentUser = Depends(require_role("manager")),  # noqa: B008
) -> dict[str, object]:
    """Return tenant audit events, newest first, for managers and admins."""

    cursor_values = _decode_cursor(cursor) if cursor else None
    conditions = ["tenant_id = %s"]
    params: list[object] = [user.tenant_id]
    if entity_type:
        conditions.append("entity_type = %s")
        params.append(entity_type)
    if entity_id is not None:
        conditions.append("entity_id = %s")
        params.append(entity_id)
    if cursor_values is not None:
        conditions.append('("at", id) < (%s, %s)')
        params.extend(cursor_values)

    params.append(limit + 1)
    with tenant_connection(user.tenant_id) as conn:
        rows = conn.execute(
            f"""
            select id, actor_type, actor_id, action, entity_type, entity_id,
                   before, after, agent_run_id, "at"
            from audit_log
            where {' and '.join(conditions)}
            order by "at" desc, id desc
            limit %s
            """,
            params,
        ).fetchall()

    has_more = len(rows) > limit
    page_rows = rows[:limit]
    items = [_serialize(row) for row in page_rows]
    next_cursor = None
    if has_more:
        last = page_rows[-1]
        next_cursor = _encode_cursor(last[9], last[0])
    return {"items": items, "next_cursor": next_cursor}
