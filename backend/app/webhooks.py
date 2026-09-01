"""Clerk webhook verification and local tenant/user mirror synchronization."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any, cast
from uuid import NAMESPACE_URL, UUID, uuid5

import psycopg
from fastapi import APIRouter, HTTPException, Request, Response
from psycopg.types.json import Jsonb
from svix.webhooks import Webhook, WebhookVerificationError

from .tenancy import admin_connection, tenant_connection

router = APIRouter()

ROLE_RANKS = {"staff": 10, "manager": 20, "admin": 30}


def _mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _string(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _organization_id(data: Mapping[str, object]) -> str | None:
    direct = _string(data.get("organization_id"))
    if direct:
        return direct
    organization = _mapping(data.get("organization"))
    return _string(organization.get("id"))


def _user_id(data: Mapping[str, object]) -> str | None:
    direct = _string(data.get("user_id"))
    if direct:
        return direct
    public_user_data = _mapping(data.get("public_user_data"))
    return _string(public_user_data.get("user_id"))


def _email(data: Mapping[str, object]) -> str | None:
    for key in ("email_address", "email", "identifier"):
        value = _string(data.get(key))
        if value and "@" in value:
            return value

    public_user_data = _mapping(data.get("public_user_data"))
    for key in ("email_address", "email", "identifier"):
        value = _string(public_user_data.get(key))
        if value and "@" in value:
            return value

    addresses = data.get("email_addresses")
    if not isinstance(addresses, list):
        addresses = public_user_data.get("email_addresses")
    if isinstance(addresses, list):
        primary_id = _string(data.get("primary_email_address_id"))
        candidates = [item for item in addresses if isinstance(item, Mapping)]
        for address in candidates:
            if _string(address.get("id")) == primary_id:
                email = _string(address.get("email_address"))
                if email and "@" in email:
                    return email
        for address in candidates:
            email = _string(address.get("email_address"))
            if email and "@" in email:
                return email
    return None


def _role_name(data: Mapping[str, object]) -> str:
    role = _string(data.get("role"))
    if role is None:
        raise HTTPException(status_code=400, detail="Clerk membership has no role")
    role_name = role.removeprefix("org:")
    if role_name not in ROLE_RANKS:
        raise HTTPException(status_code=400, detail="Unsupported Clerk organization role")
    return role_name


def _tenant_for_org(org_id: str) -> UUID | None:
    with admin_connection() as conn:
        row = conn.execute("select id from tenants where clerk_org_id = %s", (org_id,)).fetchone()
    return cast(UUID, row[0]) if row else None


def _tenant_ids() -> list[UUID]:
    # ``tenants`` is the identity map, not business data. Each user-row query
    # below is still made through a tenant_connection.
    with admin_connection() as conn:
        rows = conn.execute("select id from tenants order by id").fetchall()
    return [cast(UUID, row[0]) for row in rows]


def _event_seen(conn: psycopg.Connection[Any], tenant_id: UUID, event_id: str) -> bool:
    row = conn.execute(
        """
        select exists(
            select 1 from audit_log
            where tenant_id = %s and action = 'clerk_webhook' and after->>'event_id' = %s
        )
        """,
        (tenant_id, event_id),
    ).fetchone()
    return bool(row and row[0])


def _external_uuid(kind: str, value: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"keptcash:clerk:{kind}:{value}")


def _audit(
    conn: psycopg.Connection[Any],
    *,
    tenant_id: UUID,
    event_id: str,
    event_type: str,
    entity_type: str,
    entity_id: UUID,
    before: Mapping[str, object] | None,
    after: Mapping[str, object],
) -> None:
    after_data = {"event_id": event_id, "event_type": event_type, **after}
    conn.execute(
        """
        insert into audit_log
          (tenant_id, actor_type, action, entity_type, entity_id, before, after)
        values (%s, 'system', 'clerk_webhook', %s, %s, %s, %s)
        """,
        (
            tenant_id,
            entity_type,
            entity_id,
            Jsonb(dict(before)) if before is not None else None,
            Jsonb(after_data),
        ),
    )


def _snapshot(row: tuple[object, ...] | None) -> dict[str, object] | None:
    if row is None:
        return None
    return {
        "id": str(row[0]),
        "clerk_user_id": row[1],
        "email": row[2],
        "clerk_role": row[3],
        "mfa_enrolled": row[4],
    }


def _handle_organization_created(
    data: Mapping[str, object], event_id: str, event_type: str
) -> None:
    clerk_org_id = _string(data.get("id"))
    if clerk_org_id is None:
        raise HTTPException(status_code=400, detail="Clerk organization has no id")
    name = _string(data.get("name")) or clerk_org_id

    with admin_connection() as conn:
        row = conn.execute(
            "select id from tenants where clerk_org_id = %s", (clerk_org_id,)
        ).fetchone()
        if row is None:
            tenant_id = cast(UUID, conn.execute(
                """
                insert into tenants (clerk_org_id, name)
                values (%s, %s)
                returning id
                """,
                (clerk_org_id, name),
            ).fetchone()[0])
        else:
            tenant_id = cast(UUID, row[0])

    with tenant_connection(tenant_id) as conn:
        if _event_seen(conn, tenant_id, event_id):
            return
        for role_name, rank in ROLE_RANKS.items():
            conn.execute(
                """
                insert into roles (tenant_id, clerk_role, name, rank)
                values (%s, %s, %s, %s)
                on conflict (tenant_id, name) do update
                set clerk_role = excluded.clerk_role, rank = excluded.rank
                """,
                (tenant_id, f"org:{role_name}", role_name, rank),
            )
        _audit(
            conn,
            tenant_id=tenant_id,
            event_id=event_id,
            event_type=event_type,
            entity_type="tenant",
            entity_id=tenant_id,
            before=None,
            after={"clerk_org_id": clerk_org_id, "name": name},
        )


def _handle_membership(
    data: Mapping[str, object], event_id: str, event_type: str, *, deleted: bool
) -> None:
    clerk_org_id = _organization_id(data)
    clerk_user_id = _user_id(data)
    if clerk_org_id is None or clerk_user_id is None:
        raise HTTPException(
            status_code=400, detail="Clerk membership is missing organization or user"
        )
    tenant_id = _tenant_for_org(clerk_org_id)
    if tenant_id is None:
        # Returning 500 makes Svix retry an out-of-order membership event after
        # the organization's created event arrives.
        raise HTTPException(status_code=500, detail="Clerk organization mirror is not ready")

    with tenant_connection(tenant_id) as conn:
        if _event_seen(conn, tenant_id, event_id):
            return
        row = conn.execute(
            """
            select u.id, u.clerk_user_id, u.email, r.clerk_role, u.mfa_enrolled
            from users u
            join roles r on r.id = u.role_id and r.tenant_id = u.tenant_id
            where u.tenant_id = %s and u.clerk_user_id = %s
            """,
            (tenant_id, clerk_user_id),
        ).fetchone()
        before = _snapshot(row)

        if deleted:
            if row is not None:
                conn.execute(
                    "delete from users where tenant_id = %s and clerk_user_id = %s",
                    (tenant_id, clerk_user_id),
                )
            entity_id = cast(UUID, row[0]) if row else _external_uuid("user", clerk_user_id)
            _audit(
                conn,
                tenant_id=tenant_id,
                event_id=event_id,
                event_type=event_type,
                entity_type="user",
                entity_id=entity_id,
                before=before,
                after={"clerk_user_id": clerk_user_id, "deleted": True},
            )
            return

        role_name = _role_name(data)
        role_row = conn.execute(
            "select id from roles where tenant_id = %s and clerk_role = %s",
            (tenant_id, f"org:{role_name}"),
        ).fetchone()
        if role_row is None:
            raise HTTPException(status_code=500, detail="Clerk role mirror is not ready")
        email = _email(data) or (str(row[2]) if row else None)
        if email is None:
            raise HTTPException(status_code=400, detail="Clerk membership has no email")

        if row is None:
            inserted = conn.execute(
                """
                insert into users (tenant_id, clerk_user_id, email, role_id)
                values (%s, %s, %s, %s)
                on conflict (clerk_user_id) do nothing
                returning id
                """,
                (tenant_id, clerk_user_id, email, role_row[0]),
            ).fetchone()
            if inserted is None:
                raise HTTPException(status_code=500, detail="Clerk user belongs to another tenant")
            entity_id = cast(UUID, inserted[0])
        else:
            entity_id = cast(UUID, row[0])
            conn.execute(
                """
                update users
                set email = %s, role_id = %s
                where tenant_id = %s and id = %s
                """,
                (email, role_row[0], tenant_id, entity_id),
            )
        _audit(
            conn,
            tenant_id=tenant_id,
            event_id=event_id,
            event_type=event_type,
            entity_type="user",
            entity_id=entity_id,
            before=before,
            after={
                "clerk_user_id": clerk_user_id,
                "email": email,
                "clerk_role": f"org:{role_name}",
            },
        )


def _handle_user_updated(data: Mapping[str, object], event_id: str, event_type: str) -> None:
    clerk_user_id = _string(data.get("id"))
    if clerk_user_id is None:
        raise HTTPException(status_code=400, detail="Clerk user has no id")
    email = _email(data)
    mfa_value = data.get("two_factor_enabled")
    if not isinstance(mfa_value, bool):
        mfa_value = data.get("two_factor_authentication_enabled")
    mfa_enrolled = mfa_value if isinstance(mfa_value, bool) else None

    for tenant_id in _tenant_ids():
        with tenant_connection(tenant_id) as conn:
            if _event_seen(conn, tenant_id, event_id):
                continue
            row = conn.execute(
                """
                select u.id, u.clerk_user_id, u.email, r.clerk_role, u.mfa_enrolled
                from users u
                join roles r on r.id = u.role_id and r.tenant_id = u.tenant_id
                where u.tenant_id = %s and u.clerk_user_id = %s
                """,
                (tenant_id, clerk_user_id),
            ).fetchone()
            if row is None:
                continue
            before = _snapshot(row)
            if email is not None and mfa_enrolled is not None:
                conn.execute(
                    """
                    update users set email = %s, mfa_enrolled = %s
                    where tenant_id = %s and id = %s
                    """,
                    (email, mfa_enrolled, tenant_id, row[0]),
                )
            elif email is not None:
                conn.execute(
                    "update users set email = %s where tenant_id = %s and id = %s",
                    (email, tenant_id, row[0]),
                )
            elif mfa_enrolled is not None:
                conn.execute(
                    "update users set mfa_enrolled = %s where tenant_id = %s and id = %s",
                    (mfa_enrolled, tenant_id, row[0]),
                )
            _audit(
                conn,
                tenant_id=tenant_id,
                event_id=event_id,
                event_type=event_type,
                entity_type="user",
                entity_id=cast(UUID, row[0]),
                before=before,
                after={
                    "clerk_user_id": clerk_user_id,
                    "email": email,
                    "mfa_enrolled": mfa_enrolled,
                },
            )


def _handle_event(payload: Mapping[str, object], event_id: str) -> None:
    event_type = _string(payload.get("type"))
    data = _mapping(payload.get("data"))
    if event_type == "organization.created":
        _handle_organization_created(data, event_id, event_type)
    elif event_type == "organizationMembership.created":
        _handle_membership(data, event_id, event_type, deleted=False)
    elif event_type == "organizationMembership.updated":
        _handle_membership(data, event_id, event_type, deleted=False)
    elif event_type == "organizationMembership.deleted":
        _handle_membership(data, event_id, event_type, deleted=True)
    elif event_type == "user.updated":
        _handle_user_updated(data, event_id, event_type)


@router.post("/webhooks/clerk", status_code=204)
async def clerk_webhook(request: Request) -> Response:
    secret = os.environ.get("CLERK_WEBHOOK_SECRET")
    if not secret:
        raise HTTPException(status_code=500, detail="CLERK_WEBHOOK_SECRET is not configured")
    body = await request.body()
    try:
        Webhook(secret).verify(body, dict(request.headers))
    except (WebhookVerificationError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="Invalid webhook signature") from exc

    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid webhook payload") from exc
    if not isinstance(payload, Mapping):
        raise HTTPException(status_code=400, detail="Invalid webhook payload")
    event_id = request.headers.get("svix-id")
    if not event_id:
        raise HTTPException(status_code=400, detail="Webhook has no event id")
    _handle_event(payload, event_id)
    return Response(status_code=204)
