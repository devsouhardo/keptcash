"""TDD coverage for Clerk role gates and webhook mirror synchronization."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

from app import seed_dev as seed_dev_module
from app.auth import CurrentUser, current_user, require_role
from app.main import app
from app.migrate import run
from app.tenancy import admin_connection
from app.webhooks import router

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")
WEBHOOK_SECRET = "whsec_dGVzdC1zZWNyZXQ="


def _db_reachable() -> bool:
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=2) as conn:
            conn.execute("select 1")
        return True
    except psycopg.Error:
        return False


pytestmark = pytest.mark.skipif(
    not _db_reachable(),
    reason=f"DATABASE_URL ({DATABASE_URL}) is unreachable; start it with scripts/dev-local.sh up",
)


if not any(getattr(route, "path", None) == "/webhooks/clerk" for route in app.routes):
    app.include_router(router)


@app.get("/test/manager-rbac")
def manager_rbac(user: CurrentUser = Depends(require_role("manager"))) -> dict[str, str]:  # noqa: B008
    return {"user_id": str(user.id)}


@pytest.fixture
def clerk_mirrors(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, object]]:
    run(DATABASE_URL)
    monkeypatch.setenv("CLERK_WEBHOOK_SECRET", WEBHOOK_SECRET)
    tenant_id = uuid4()
    org_id = f"org_{uuid4().hex}"
    users = {
        "staff": {
            "db_id": uuid4(),
            "id": f"user_{uuid4().hex}",
            "email": f"staff-{uuid4().hex}@dev.local",
        },
        "manager": {
            "db_id": uuid4(),
            "id": f"user_{uuid4().hex}",
            "email": f"manager-{uuid4().hex}@dev.local",
        },
        "admin": {
            "db_id": uuid4(),
            "id": f"user_{uuid4().hex}",
            "email": f"admin-{uuid4().hex}@dev.local",
        },
    }
    roles: dict[str, UUID] = {}

    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, clerk_org_id, name) values (%s, %s, %s)",
            (tenant_id, org_id, "RBAC Sync Test Tenant"),
        )
        for name, rank in (("staff", 10), ("manager", 20), ("admin", 30)):
            role_id = uuid4()
            roles[name] = role_id
            conn.execute(
                """
                insert into roles (id, tenant_id, clerk_role, name, rank)
                values (%s, %s, %s, %s, %s)
                """,
                (role_id, tenant_id, f"org:{name}", name, rank),
            )
        for name, user in users.items():
            conn.execute(
                """
                insert into users (id, tenant_id, clerk_user_id, email, role_id)
                values (%s, %s, %s, %s, %s)
                """,
                (user["db_id"], tenant_id, user["id"], user["email"], roles[name]),
            )

    yield {"tenant_id": tenant_id, "org_id": org_id, "users": users}

    with admin_connection() as conn:
        for user in users.values():
            conn.execute("delete from users where clerk_user_id = %s", (user["id"],))
        conn.execute("delete from roles where tenant_id = %s", (tenant_id,))
        # audit_log is append-only (issue #5); its rows FK-reference tenants,
        # so the tenant row outlives the test too. Each test uses a fresh
        # random tenant, so this is inert leftover data, not a correctness issue.


def _as_user(mirrors: dict[str, object], role: str) -> CurrentUser:
    user = mirrors["users"][role]
    return CurrentUser(
        id=user["db_id"],
        tenant_id=mirrors["tenant_id"],
        clerk_user_id=user["id"],
        email=user["email"],
        clerk_role=f"org:{role}",
    )


def _manager_response(mirrors: dict[str, object], role: str):
    app.dependency_overrides[current_user] = lambda: _as_user(mirrors, role)
    try:
        return TestClient(app).get("/test/manager-rbac")
    finally:
        app.dependency_overrides.pop(current_user, None)


def _signed_webhook(
    payload: dict[str, object], *, message_id: str | None = None
) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload, separators=(",", ":")).encode()
    message_id = message_id or f"msg_{uuid4().hex}"
    timestamp = str(int(time.time()))
    secret = base64.b64decode(WEBHOOK_SECRET.removeprefix("whsec_"))
    signed = f"{message_id}.{timestamp}.".encode() + body
    digest = base64.b64encode(hmac.new(secret, signed, hashlib.sha256).digest()).decode()
    return body, {
        "content-type": "application/json",
        "svix-id": message_id,
        "svix-timestamp": timestamp,
        "svix-signature": f"v1,{digest}",
    }


def _post_webhook(payload: dict[str, object], *, message_id: str | None = None):
    body, headers = _signed_webhook(payload, message_id=message_id)
    return TestClient(app).post("/webhooks/clerk", content=body, headers=headers)


def test_staff_is_forbidden_but_manager_and_admin_pass(clerk_mirrors: dict[str, object]) -> None:
    assert _manager_response(clerk_mirrors, "staff").status_code == 403
    assert _manager_response(clerk_mirrors, "manager").status_code == 200
    assert _manager_response(clerk_mirrors, "admin").status_code == 200


def test_bad_svix_signature_returns_401(clerk_mirrors: dict[str, object]) -> None:
    payload = {
        "type": "organizationMembership.updated",
        "data": {"organization_id": clerk_mirrors["org_id"]},
    }
    body, headers = _signed_webhook(payload)
    headers["svix-signature"] = "v1,not-a-valid-signature"

    response = TestClient(app).post("/webhooks/clerk", content=body, headers=headers)

    assert response.status_code == 401


def test_unsigned_webhook_without_secret_returns_401(
    clerk_mirrors: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLERK_WEBHOOK_SECRET")

    response = TestClient(app).post("/webhooks/clerk", json={"type": "user.created"})

    assert response.status_code == 401


def test_malformed_webhook_secret_returns_401(
    clerk_mirrors: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLERK_WEBHOOK_SECRET", "whsec_")

    response = TestClient(app).post("/webhooks/clerk", json={"type": "user.created"})

    assert response.status_code == 401


def test_membership_with_clerk_builtin_member_role_mirrors_staff(
    clerk_mirrors: dict[str, object],
) -> None:
    """org:member (Clerk's built-in role, the only non-admin one without the
    custom-roles add-on) lands on the staff mirror."""
    staff = clerk_mirrors["users"]["staff"]
    response = _post_webhook(
        {
            "type": "organizationMembership.updated",
            "data": {
                "id": f"orgmem_{uuid4().hex}",
                "organization": {"id": clerk_mirrors["org_id"]},
                "public_user_data": {"user_id": staff["id"], "identifier": staff["email"]},
                "role": "org:member",
            },
        }
    )

    assert response.status_code == 204
    with admin_connection() as conn:
        role = conn.execute(
            """
            select r.clerk_role from users u join roles r on r.id = u.role_id
            where u.tenant_id = %s and u.clerk_user_id = %s
            """,
            (clerk_mirrors["tenant_id"], staff["id"]),
        ).fetchone()
    assert role == ("org:staff",)


def test_membership_updated_changes_mirrored_role(clerk_mirrors: dict[str, object]) -> None:
    staff = clerk_mirrors["users"]["staff"]
    response = _post_webhook(
        {
            "type": "organizationMembership.updated",
            "data": {
                "id": f"orgmem_{uuid4().hex}",
                "organization": {"id": clerk_mirrors["org_id"]},
                "public_user_data": {"user_id": staff["id"], "identifier": staff["email"]},
                "role": "org:manager",
            },
        }
    )

    assert response.status_code == 204
    with admin_connection() as conn:
        role = conn.execute(
            """
            select r.clerk_role from users u join roles r on r.id = u.role_id
            where u.tenant_id = %s and u.clerk_user_id = %s
            """,
            (clerk_mirrors["tenant_id"], staff["id"]),
        ).fetchone()
    assert role == ("org:manager",)


def test_user_updated_flips_mfa_and_email(clerk_mirrors: dict[str, object]) -> None:
    staff = clerk_mirrors["users"]["staff"]
    new_email = f"updated-{uuid4().hex}@dev.local"
    response = _post_webhook(
        {
            "type": "user.updated",
            "data": {
                "id": staff["id"],
                "primary_email_address_id": "email_1",
                "email_addresses": [{"id": "email_1", "email_address": new_email}],
                "two_factor_enabled": True,
            },
        }
    )

    assert response.status_code == 204
    with admin_connection() as conn:
        row = conn.execute(
            "select email, mfa_enrolled from users where tenant_id = %s and clerk_user_id = %s",
            (clerk_mirrors["tenant_id"], staff["id"]),
        ).fetchone()
    assert row == (new_email, True)


def test_replayed_webhook_is_idempotent(clerk_mirrors: dict[str, object]) -> None:
    staff = clerk_mirrors["users"]["staff"]
    event = {
        "type": "organizationMembership.updated",
        "data": {
            "id": f"orgmem_{uuid4().hex}",
            "organization_id": clerk_mirrors["org_id"],
            "public_user_data": {"user_id": staff["id"], "identifier": staff["email"]},
            "role": "org:admin",
        },
    }
    message_id = f"msg_{uuid4().hex}"
    assert _post_webhook(event, message_id=message_id).status_code == 204
    assert _post_webhook(event, message_id=message_id).status_code == 204

    with admin_connection() as conn:
        audit_count = conn.execute(
            """
            select count(*) from audit_log
            where tenant_id = %s and action = 'clerk_webhook'
              and after->>'event_id' = %s
            """,
            (clerk_mirrors["tenant_id"], message_id),
        ).fetchone()[0]
    assert audit_count == 1


def test_organization_created_seeds_tenant_and_role_mirrors(
    clerk_mirrors: dict[str, object],
) -> None:
    org_id = f"org_{uuid4().hex}"
    response = _post_webhook(
        {"type": "organization.created", "data": {"id": org_id, "name": "New Test Tenant"}}
    )

    assert response.status_code == 204
    with admin_connection() as conn:
        tenant_row = conn.execute(
            "select id, name from tenants where clerk_org_id = %s", (org_id,)
        ).fetchone()
        assert tenant_row is not None
        roles = conn.execute(
            "select clerk_role, rank from roles where tenant_id = %s order by rank",
            (tenant_row[0],),
        ).fetchall()
        audit_count = conn.execute(
            "select count(*) from audit_log where tenant_id = %s and action = 'clerk_webhook'",
            (tenant_row[0],),
        ).fetchone()[0]
        conn.execute("delete from roles where tenant_id = %s", (tenant_row[0],))
        # audit_log is append-only (issue #5); its rows FK-reference tenants,
        # so the tenant row outlives the test too. Each test uses a fresh
        # random tenant, so this is inert leftover data, not a correctness issue.

    assert tenant_row[1] == "New Test Tenant"
    assert roles == [("org:staff", 10), ("org:manager", 20), ("org:admin", 30)]
    assert audit_count == 1


def test_membership_deleted_removes_mirrored_user(clerk_mirrors: dict[str, object]) -> None:
    staff = clerk_mirrors["users"]["staff"]
    response = _post_webhook(
        {
            "type": "organizationMembership.deleted",
            "data": {
                "organization_id": clerk_mirrors["org_id"],
                "public_user_data": {"user_id": staff["id"]},
            },
        }
    )

    assert response.status_code == 204
    with admin_connection() as conn:
        user_row = conn.execute(
            "select id from users where tenant_id = %s and clerk_user_id = %s",
            (clerk_mirrors["tenant_id"], staff["id"]),
        ).fetchone()
    assert user_row is None


def test_membership_before_organization_returns_500_for_retry(
    clerk_mirrors: dict[str, object],
) -> None:
    response = _post_webhook(
        {
            "type": "organizationMembership.created",
            "data": {
                "organization_id": f"org_missing_{uuid4().hex}",
                "public_user_data": {"user_id": "user_missing", "identifier": "missing@dev.local"},
                "role": "org:staff",
            },
        }
    )

    assert response.status_code == 500


def test_unknown_event_is_ignored(clerk_mirrors: dict[str, object]) -> None:
    response = _post_webhook(
        {"type": "session.created", "data": {"id": f"sess_{uuid4().hex}"}}
    )

    assert response.status_code == 204


def test_dev_seed_reuses_local_mirrors(monkeypatch: pytest.MonkeyPatch) -> None:
    org_id = f"org_seed_test_{uuid4().hex}"
    users = {
        role: {"id": f"user_seed_{role}_{uuid4().hex}"}
        for role in ("admin", "manager", "staff", "mfa-expired")
    }

    class FakeClerkApi:
        def __init__(self, secret_key: str) -> None:
            assert secret_key == "sk_test_seed"

        def close(self) -> None:
            pass

        def ensure_user(self, email: str, password: str) -> dict[str, str]:
            assert password == "seed-password"
            role = email.split("@", 1)[0]
            return users[role]

        def ensure_organization(self, name: str, created_by: str) -> dict[str, str]:
            assert name == "Dev Tenant"
            assert created_by == users["admin"]["id"]
            return {"id": org_id, "name": name}

        def ensure_membership(self, organization_id: str, user_id: str, role: str) -> None:
            assert organization_id == org_id
            assert user_id in {user["id"] for user in users.values()}
            assert role in {"org:admin", "org:manager", "org:staff"}

    monkeypatch.setattr(seed_dev_module, "ClerkApi", FakeClerkApi)
    monkeypatch.setenv("CLERK_SECRET_KEY", "sk_test_seed")
    monkeypatch.setenv("SEED_ADMIN_PASSWORD", "seed-password")
    monkeypatch.setenv("QBO_ENVIRONMENT", "sandbox")

    first = seed_dev_module.seed_dev()
    second = seed_dev_module.seed_dev()

    with admin_connection() as conn:
        tenant_count = conn.execute(
            "select count(*) from tenants where clerk_org_id = %s", (org_id,)
        ).fetchone()[0]
        role_count = conn.execute(
            "select count(*) from roles where tenant_id = %s", (first,)
        ).fetchone()[0]
        user_count = conn.execute(
            "select count(*) from users where tenant_id = %s", (first,)
        ).fetchone()[0]
        mfa_expired_created_at = conn.execute(
            "select created_at from users where tenant_id = %s and clerk_user_id = %s",
            (first, users["mfa-expired"]["id"]),
        ).fetchone()
        conn.execute("delete from users where tenant_id = %s", (first,))
        conn.execute("delete from roles where tenant_id = %s", (first,))
        # audit_log is append-only (issue #5); its rows FK-reference tenants,
        # so the tenant row outlives the test too. Each test uses a fresh
        # random tenant, so this is inert leftover data, not a correctness issue.

    assert first == second
    assert tenant_count == 1
    assert role_count == 3
    # The three role users, plus #47's grace-expired fixture (mfa-expired@dev.example.com).
    assert user_count == 4
    # Backdated past the default 7-day grace on insert; re-running seed_dev()
    # (the `second` call above) must never touch it once it exists.
    assert mfa_expired_created_at is not None
    assert mfa_expired_created_at[0] < datetime.now(UTC) - timedelta(days=7)
