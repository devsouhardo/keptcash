"""Notifications (planning pack §8): exactly 3 kinds, one shared writer.

`approval_pending` and `manager_flag` target a case's `assigned_to` when set,
else fan out to every manager+admin on the tenant; `sync_error` always fans
out to every admin. `notify()` is the single insert path — every kind goes
through it rather than its own bespoke statement.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg.types.json import Jsonb

from .auth import CurrentUser, current_user
from .tenancy import tenant_connection

NotificationKind = Literal["approval_pending", "manager_flag", "sync_error"]

# rank thresholds per §8's fan-out rule (roles.rank: staff=10, manager=20, admin=30).
_MIN_FANOUT_RANK: dict[NotificationKind, int] = {
    "approval_pending": 20,
    "manager_flag": 20,
    "sync_error": 30,
}
_CASE_SCOPED_KINDS = frozenset({"approval_pending", "manager_flag"})


def _rank_fanout(conn: psycopg.Connection[Any], tenant_id: UUID, min_rank: int) -> list[UUID]:
    rows = conn.execute(
        """
        select u.id
        from users u
        join roles r on r.id = u.role_id and r.tenant_id = u.tenant_id
        where u.tenant_id = %s and r.rank >= %s
        """,
        (tenant_id, min_rank),
    ).fetchall()
    return [row[0] for row in rows]


def _case_fanout(
    conn: psycopg.Connection[Any], tenant_id: UUID, case_id: UUID, min_rank: int
) -> list[UUID]:
    row = conn.execute(
        "select assigned_to from collection_cases where tenant_id = %s and id = %s",
        (tenant_id, case_id),
    ).fetchone()
    if row is None:
        raise LookupError(f"collection case {case_id} not found")
    assigned_to = row[0]
    if assigned_to is not None:
        return [assigned_to]
    return _rank_fanout(conn, tenant_id, min_rank)


def notify(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    kind: NotificationKind,
    payload: Mapping[str, object],
    *,
    case_id: UUID | None = None,
) -> None:
    """Insert one `notifications` row per fan-out target for `kind`.

    Runs inside the caller's already-open transaction. `case_id` is required
    for the two case-scoped kinds (it decides whether `assigned_to` narrows
    the fan-out) and ignored for `sync_error`, which always targets admins.
    """

    if kind in _CASE_SCOPED_KINDS:
        if case_id is None:
            raise ValueError(f"{kind} notifications require a case_id")
        targets = _case_fanout(conn, tenant_id, case_id, _MIN_FANOUT_RANK[kind])
    elif kind == "sync_error":
        targets = _rank_fanout(conn, tenant_id, _MIN_FANOUT_RANK[kind])
    else:
        raise ValueError(f"unknown notification kind {kind!r}")

    payload_json = Jsonb(dict(payload))
    for user_id in targets:
        conn.execute(
            """
            insert into notifications (tenant_id, user_id, kind, payload)
            values (%s, %s, %s, %s)
            """,
            (tenant_id, user_id, kind, payload_json),
        )


def _encode_cursor(unread: bool, created_at: datetime, notification_id: UUID) -> str:
    value = json.dumps(
        {"unread": unread, "created_at": created_at.isoformat(), "id": str(notification_id)},
        separators=(",", ":"),
    )
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[int, datetime, UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = json.loads(base64.urlsafe_b64decode(padded).decode())
        unread = bool(value["unread"])
        created_at = datetime.fromisoformat(value["created_at"])
        notification_id = UUID(value["id"])
    except (
        ValueError,
        TypeError,
        KeyError,
        json.JSONDecodeError,
        UnicodeDecodeError,
        binascii.Error,
    ) as exc:
        raise HTTPException(status_code=400, detail="Invalid notifications cursor") from exc
    return (1 if unread else 0, created_at, notification_id)


def _serialize(row: tuple[object, ...]) -> dict[str, object]:
    notification_id, kind, payload, created_at, read_at = row
    assert isinstance(created_at, datetime)
    return {
        "id": str(notification_id),
        "kind": kind,
        "payload": payload,
        "created_at": created_at.isoformat(),
        "read_at": read_at.isoformat() if isinstance(read_at, datetime) else None,
    }


router = APIRouter()

_UNREAD_RANK = "case when read_at is null then 1 else 0 end"


@router.get("/notifications")
def list_notifications(
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    user: CurrentUser = Depends(current_user),  # noqa: B008
) -> dict[str, object]:
    """The caller's own notifications, unread first, newest first within each group."""

    conditions = ["tenant_id = %s", "user_id = %s"]
    params: list[object] = [user.tenant_id, user.id]
    if cursor is not None:
        conditions.append(f"({_UNREAD_RANK}, created_at, id) < (%s, %s, %s)")
        params.extend(_decode_cursor(cursor))

    params.append(limit + 1)
    with tenant_connection(user.tenant_id) as conn:
        rows = conn.execute(
            f"""
            select id, kind, payload, created_at, read_at
            from notifications
            where {' and '.join(conditions)}
            order by {_UNREAD_RANK} desc, created_at desc, id desc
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
        next_cursor = _encode_cursor(last[4] is None, last[3], last[0])
    return {"items": items, "next_cursor": next_cursor}


@router.post("/notifications/{notification_id}/read")
def mark_notification_read(
    notification_id: UUID,
    user: CurrentUser = Depends(current_user),  # noqa: B008
) -> dict[str, object]:
    """Mark one of the caller's own notifications read; idempotent.

    A foreign or another user's notification id 404s (never 403 — existence
    must not leak), matching the convention set by `/invoices/{id}`.
    """

    with tenant_connection(user.tenant_id) as conn:
        row = conn.execute(
            """
            update notifications
            set read_at = coalesce(read_at, now())
            where tenant_id = %s and id = %s and user_id = %s
            returning read_at
            """,
            (user.tenant_id, notification_id, user.id),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Notification not found")
    return {"id": str(notification_id), "read_at": row[0].isoformat()}
