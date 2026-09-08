"""TDD coverage for the MFA enforcement policy (issue #46).

MFA itself is Clerk's (enrollment, verification, session claims). This module
proves the backend policy layer: `require_mfa` blocks an unenrolled user once
their tenant's grace period has elapsed, and never blocks the Clerk webhook.
"""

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

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends
from fastapi.testclient import TestClient
from jose import jwt
from psycopg.types.json import Jsonb

from app.auth import CurrentUser, require_mfa, reset_auth_caches
from app.main import app
from app.migrate import run
from app.tenancy import admin_connection
from app.webhooks import router as webhook_router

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
    app.include_router(webhook_router)


@app.get("/test/mfa-gate")
def _mfa_gate(user: CurrentUser = Depends(require_mfa)) -> dict[str, str]:  # noqa: B008
    """Test-only route proving `require_mfa` gates a route by itself."""

    return {"user_id": str(user.id)}


def _base64url(value: int) -> str:
    byte_length = (value.bit_length() + 7) // 8
    return base64.urlsafe_b64encode(value.to_bytes(byte_length, "big")).rstrip(b"=").decode()


@pytest.fixture
def mfa_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, object]]:
    """A tenant + role + Clerk session, ready for a caller-controlled user row."""

    run(DATABASE_URL)

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_numbers = private_key.public_key().public_numbers()
    jwks = {
        "keys": [
            {
                "kty": "RSA",
                "kid": "mfa-test-key",
                "use": "sig",
                "alg": "RS256",
                "n": _base64url(public_numbers.n),
                "e": _base64url(public_numbers.e),
            }
        ]
    }
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    issuer = "https://mfa-test.clerk.accounts.dev"
    authorized_party = "http://testserver"
    clerk_user_id = f"user_{uuid4().hex}"
    clerk_org_id = f"org_{uuid4().hex}"
    email = f"mfa-{uuid4().hex}@example.test"

    monkeypatch.setenv("CLERK_SECRET_KEY", "sk_test_mfa_policy")
    monkeypatch.setenv("CLERK_FRONTEND_API_URL", issuer)
    monkeypatch.setenv("CLERK_AUTHORIZED_PARTIES", authorized_party)
    monkeypatch.setenv("CLERK_JWKS_URL", f"{issuer}/.well-known/jwks.json")
    monkeypatch.setenv("CLERK_WEBHOOK_SECRET", WEBHOOK_SECRET)
    reset_auth_caches()

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        request = httpx.Request("GET", url)
        if url == os.environ["CLERK_JWKS_URL"]:
            return httpx.Response(200, json=jwks, request=request)
        return httpx.Response(
            200,
            json={
                "id": clerk_user_id,
                "primary_email_address_id": "email_1",
                "email_addresses": [{"id": "email_1", "email_address": email}],
            },
            request=request,
        )

    monkeypatch.setattr("app.auth.httpx.get", fake_get)

    token = jwt.encode(
        {
            "sub": clerk_user_id,
            "iss": issuer,
            "exp": datetime.now(UTC) + timedelta(minutes=5),
            "iat": datetime.now(UTC),
            "azp": authorized_party,
            "org_id": clerk_org_id,
            "org_role": "org:staff",
        },
        private_pem,
        algorithm="RS256",
        headers={"kid": "mfa-test-key"},
    )

    tenant_id = uuid4()
    role_id = uuid4()

    yield {
        "tenant_id": tenant_id,
        "role_id": role_id,
        "clerk_org_id": clerk_org_id,
        "clerk_user_id": clerk_user_id,
        "email": email,
        "token": token,
    }

    with admin_connection() as conn:
        conn.execute("delete from users where tenant_id = %s", (tenant_id,))
        conn.execute("delete from roles where tenant_id = %s", (tenant_id,))


def _seed(
    env: dict[str, object],
    *,
    mfa_enrolled: bool,
    created_at: datetime,
    mfa_grace_days: int | None = None,
) -> UUID:
    """Insert the tenant/role/user mirror rows directly, with full control over
    the fields that drive the grace calculation."""

    settings: dict[str, object] = (
        {} if mfa_grace_days is None else {"mfa_grace_days": mfa_grace_days}
    )
    user_id = uuid4()
    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, clerk_org_id, name, settings) values (%s, %s, %s, %s)",
            (env["tenant_id"], env["clerk_org_id"], "MFA Policy Test Tenant", Jsonb(settings)),
        )
        conn.execute(
            """
            insert into roles (id, tenant_id, clerk_role, name, rank)
            values (%s, %s, %s, %s, %s)
            """,
            (env["role_id"], env["tenant_id"], "org:staff", "staff", 10),
        )
        conn.execute(
            """
            insert into users
              (id, tenant_id, clerk_user_id, email, role_id, mfa_enrolled, created_at)
            values (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                user_id,
                env["tenant_id"],
                env["clerk_user_id"],
                env["email"],
                env["role_id"],
                mfa_enrolled,
                created_at,
            ),
        )
    return user_id


def _gate_response(env: dict[str, object]):
    return TestClient(app).get(
        "/test/mfa-gate", headers={"Authorization": f"Bearer {env['token']}"}
    )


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


def test_unenrolled_user_inside_grace_is_allowed(mfa_env: dict[str, object]) -> None:
    _seed(mfa_env, mfa_enrolled=False, created_at=datetime.now(UTC))

    response = _gate_response(mfa_env)

    assert response.status_code == 200


def test_unenrolled_user_past_grace_is_blocked(mfa_env: dict[str, object]) -> None:
    created_at = datetime.now(UTC) - timedelta(days=8)
    _seed(mfa_env, mfa_enrolled=False, created_at=created_at)

    response = _gate_response(mfa_env)

    assert response.status_code == 403
    body = response.json()["detail"]
    assert body["code"] == "mfa_required"
    expected_deadline = created_at + timedelta(days=7)
    assert datetime.fromisoformat(body["deadline"]) == expected_deadline


def test_mfa_grace_days_env_overrides_default(
    mfa_env: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    """MFA_GRACE_DAYS (deploy-wide default, e.g. a testing phase without
    authenticators) replaces the 7-day default; a tenant setting still wins."""
    monkeypatch.setenv("MFA_GRACE_DAYS", "365")
    created_at = datetime.now(UTC) - timedelta(days=8)
    _seed(mfa_env, mfa_enrolled=False, created_at=created_at)

    assert _gate_response(mfa_env).status_code == 200


def test_enrolled_user_is_allowed(mfa_env: dict[str, object]) -> None:
    created_at = datetime.now(UTC) - timedelta(days=100)
    _seed(mfa_env, mfa_enrolled=True, created_at=created_at)

    response = _gate_response(mfa_env)

    assert response.status_code == 200


def test_webhook_flipping_mfa_enrolled_lifts_the_block(mfa_env: dict[str, object]) -> None:
    created_at = datetime.now(UTC) - timedelta(days=8)
    _seed(mfa_env, mfa_enrolled=False, created_at=created_at)
    assert _gate_response(mfa_env).status_code == 403

    webhook_response = _post_webhook(
        {
            "type": "user.updated",
            "data": {
                "id": mfa_env["clerk_user_id"],
                "primary_email_address_id": "email_1",
                "email_addresses": [
                    {"id": "email_1", "email_address": mfa_env["email"]}
                ],
                "two_factor_enabled": True,
            },
        }
    )
    assert webhook_response.status_code == 204

    assert _gate_response(mfa_env).status_code == 200


def test_clerk_webhook_route_is_exempt_from_mfa(mfa_env: dict[str, object]) -> None:
    created_at = datetime.now(UTC) - timedelta(days=8)
    _seed(mfa_env, mfa_enrolled=False, created_at=created_at)
    assert _gate_response(mfa_env).status_code == 403

    response = _post_webhook(
        {
            "type": "user.updated",
            "data": {
                "id": mfa_env["clerk_user_id"],
                "primary_email_address_id": "email_1",
                "email_addresses": [
                    {"id": "email_1", "email_address": mfa_env["email"]}
                ],
                "two_factor_enabled": False,
            },
        }
    )

    assert response.status_code == 204
