"""TDD coverage for the QuickBooks Online OAuth connector."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import psycopg
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.auth import CurrentUser, current_user
from app.connectors.qbo import QBORequestError, qbo_access_token
from app.main import app
from app.migrate import run
from app.tenancy import admin_connection

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")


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


@pytest.fixture
def qbo_fixture(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, object]]:
    run(DATABASE_URL)
    tenant_id = uuid4()
    user_id = uuid4()
    role_id = uuid4()
    clerk_user_id = f"user_qbo_{uuid4().hex}"
    email = f"qbo-admin-{uuid4().hex}@dev.local"
    encryption_key = Fernet.generate_key()
    monkeypatch.setenv("APP_ENCRYPTION_KEY", encryption_key.decode())
    monkeypatch.setenv("QBO_CLIENT_ID", "qbo-client-id")
    monkeypatch.setenv("QBO_CLIENT_SECRET", "qbo-client-secret")
    monkeypatch.setenv("QBO_ENVIRONMENT", "sandbox")
    monkeypatch.setenv("QBO_REDIRECT_URI", "http://localhost:8000/integrations/qbo/callback")

    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, clerk_org_id, name) values (%s, %s, %s)",
            (tenant_id, f"org_qbo_{uuid4().hex}", "QBO OAuth Test Tenant"),
        )
        conn.execute(
            """
            insert into roles (id, tenant_id, clerk_role, name, rank)
            values (%s, %s, 'org:admin', 'admin', 30)
            """,
            (role_id, tenant_id),
        )
        conn.execute(
            """
            insert into users (id, tenant_id, clerk_user_id, email, role_id)
            values (%s, %s, %s, %s, %s)
            """,
            (user_id, tenant_id, clerk_user_id, email, role_id),
        )

    yield {
        "tenant_id": tenant_id,
        "user_id": user_id,
        "encryption_key": encryption_key,
    }

    app.dependency_overrides.pop(current_user, None)
    with admin_connection() as conn:
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        conn.execute("delete from jobs where tenant_id = %s", (tenant_id,))
        conn.execute("delete from integrations where tenant_id = %s", (tenant_id,))
        conn.execute("delete from notifications where tenant_id = %s", (tenant_id,))
        conn.execute("delete from users where tenant_id = %s", (tenant_id,))
        conn.execute("delete from roles where tenant_id = %s", (tenant_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


def _as_admin(fixture: dict[str, object]) -> CurrentUser:
    return CurrentUser(
        id=fixture["user_id"],
        tenant_id=fixture["tenant_id"],
        clerk_user_id="qbo-admin",
        email="qbo-admin@dev.local",
        clerk_role="org:admin",
    )


def _client(fixture: dict[str, object]) -> TestClient:
    app.dependency_overrides[current_user] = lambda: _as_admin(fixture)
    return TestClient(app)


def test_qbo_callback_encrypts_tokens_and_refresh_rotates_them(
    qbo_fixture: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    token_calls: list[dict[str, str]] = []

    def token_endpoint(request: httpx.Request) -> httpx.Response:
        # This fixture intentionally avoids depending on the connector's internal
        # HTTP client; the production endpoint still receives a normal form post.
        values = {
            pair.split("=", 1)[0]: pair.split("=", 1)[1]
            for pair in request.content.decode().split("&")
        }
        token_calls.append(values)
        if values["grant_type"] == "authorization_code":
            return httpx.Response(
                200,
                json={
                    "access_token": "access-initial",
                    "refresh_token": "refresh-initial",
                    "token_type": "bearer",
                    "expires_in": 0,
                    "x_refresh_token_expires_in": 86400,
                },
            )
        return httpx.Response(
            200,
            json={
                "access_token": "access-refreshed",
                "refresh_token": "refresh-rotated",
                "token_type": "bearer",
                "expires_in": 3600,
                "x_refresh_token_expires_in": 86400,
            },
        )

    transport = httpx.MockTransport(token_endpoint)
    monkeypatch.setattr("app.connectors.qbo._http_transport", transport)
    client = _client(qbo_fixture)

    connect = client.post("/integrations/qbo/connect")
    assert connect.status_code == 200
    authorize_url = httpx.URL(connect.json()["authorize_url"])
    state = connect.json()["state"]
    assert authorize_url.host == "appcenter.intuit.com"
    assert authorize_url.params["state"] == state
    assert authorize_url.params["response_type"] == "code"

    mismatch = client.get(
        "/integrations/qbo/callback",
        params={"code": "code-123", "state": "wrong-state", "realmId": "123456789"},
    )
    assert mismatch.status_code == 400

    callback = client.get(
        "/integrations/qbo/callback",
        params={"code": "code-123", "state": state, "realmId": "123456789"},
    )
    assert callback.status_code == 200
    assert callback.json() == {"provider": "qbo", "status": "connected"}

    with admin_connection() as conn:
        stored = conn.execute(
            """
            select oauth_tokens, status
            from integrations
            where tenant_id = %s and provider = 'qbo'
            """,
            (qbo_fixture["tenant_id"],),
        ).fetchone()
    assert stored is not None
    blob, status = stored
    assert status == "connected"
    assert b"access-initial" not in blob
    assert b"refresh-initial" not in blob
    decrypted = json.loads(Fernet(qbo_fixture["encryption_key"]).decrypt(blob))
    assert decrypted["access_token"] == "access-initial"
    assert decrypted["refresh_token"] == "refresh-initial"
    assert decrypted["realm_id"] == "123456789"
    with admin_connection() as conn:
        audit_row = conn.execute(
            """
            select action, after
            from audit_log
            where tenant_id = %s and entity_type = 'integration'
            order by id desc
            limit 1
            """,
            (qbo_fixture["tenant_id"],),
        ).fetchone()
    assert audit_row == (
        "qbo_connected",
        {"provider": "qbo", "status": "connected"},
    )

    from app.connectors.qbo import qbo_access_token

    assert qbo_access_token(qbo_fixture["tenant_id"]) == "access-refreshed"
    assert token_calls[1]["grant_type"] == "refresh_token"
    assert token_calls[1]["refresh_token"] == "refresh-initial"
    with admin_connection() as conn:
        rotated_blob = conn.execute(
            "select oauth_tokens from integrations where tenant_id = %s and provider = 'qbo'",
            (qbo_fixture["tenant_id"],),
        ).fetchone()[0]
    rotated = json.loads(Fernet(qbo_fixture["encryption_key"]).decrypt(rotated_blob))
    assert rotated["access_token"] == "access-refreshed"
    assert rotated["refresh_token"] == "refresh-rotated"
    assert "access-initial" not in caplog.text
    assert "refresh-initial" not in caplog.text
    assert "access-refreshed" not in caplog.text
    assert "refresh-rotated" not in caplog.text


def test_integrations_list_is_tenant_scoped_and_production_is_guarded(
    qbo_fixture: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(qbo_fixture)
    response = client.get("/integrations")
    assert response.status_code == 200
    assert response.json() == {"items": []}

    monkeypatch.setenv("QBO_ENVIRONMENT", "production")
    refused = client.post("/integrations/qbo/connect")
    assert refused.status_code == 503


def test_integrations_list_exposes_connection_health(qbo_fixture: dict[str, object]) -> None:
    with admin_connection() as conn:
        conn.execute(
            """
            insert into integrations
              (tenant_id, provider, oauth_tokens, status, last_sync_at, sync_health)
            values (%s, 'qbo', %s, 'connected', %s, %s)
            """,
            (
                qbo_fixture["tenant_id"],
                b"test-encrypted-token",
                datetime.now(UTC) - timedelta(minutes=2),
                json.dumps({"invoices": 3, "failed": 0}),
            ),
        )

    response = _client(qbo_fixture).get("/integrations")
    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["provider"] == "qbo"
    assert item["status"] == "connected"
    assert item["last_sync_at"]
    assert item["sync_health"] == {"invoices": 3, "failed": 0}


def _connect_qbo(fixture: dict[str, object]) -> None:
    """Give the tenant a connected QBO integration (token contents irrelevant here)."""
    key = fixture["encryption_key"]
    blob = Fernet(key).encrypt(json.dumps({"realm_id": "sandbox-realm-123"}).encode())
    with admin_connection() as conn:
        conn.execute(
            """
            insert into integrations (tenant_id, provider, oauth_tokens, status)
            values (%s, 'qbo', %s, 'connected')
            on conflict (tenant_id, provider) do update set status = 'connected'
            """,
            (fixture["tenant_id"], blob),
        )


def test_manual_sync_trigger_enqueues_a_job(qbo_fixture: dict[str, object]) -> None:
    """POST /integrations/qbo/sync queues an immediate sync for the tenant."""
    from app.tenancy import tenant_connection

    tenant_id = qbo_fixture["tenant_id"]
    _connect_qbo(qbo_fixture)
    client = _client(qbo_fixture)

    response = client.post("/integrations/qbo/sync")

    assert response.status_code == 202, response.text
    assert response.json()["status"] == "queued"

    with tenant_connection(tenant_id) as conn:
        rows = conn.execute(
            "select kind, status from jobs where tenant_id = %s and kind = 'qbo_sync'",
            (tenant_id,),
        ).fetchall()
    assert len(rows) == 1
    assert rows[0][1] == "queued"


def test_manual_sync_trigger_requires_manager(qbo_fixture: dict[str, object]) -> None:
    """Staff must not be able to trigger a sync."""
    staff_user = CurrentUser(
        id=qbo_fixture["user_id"],
        tenant_id=qbo_fixture["tenant_id"],
        clerk_user_id="qbo-staff",
        email="qbo-staff@dev.local",
        clerk_role="org:staff",
    )
    with admin_connection() as conn:
        conn.execute(
            "update roles set clerk_role = 'org:staff', name = 'staff', rank = 10"
            " where tenant_id = %s",
            (qbo_fixture["tenant_id"],),
        )
    app.dependency_overrides[current_user] = lambda: staff_user
    response = TestClient(app).post("/integrations/qbo/sync")
    assert response.status_code == 403, response.text


def test_a_failed_refresh_marks_the_qbo_integration_as_error(
    qbo_fixture: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An expired Intuit grant must stop reporting itself as connected."""

    stage = {"refresh_fails": False}

    def token_endpoint(request: httpx.Request) -> httpx.Response:
        values = {
            pair.split("=", 1)[0]: pair.split("=", 1)[1]
            for pair in request.content.decode().split("&")
        }
        if values["grant_type"] == "refresh_token" and stage["refresh_fails"]:
            return httpx.Response(400, json={"error": "invalid_grant"})
        return httpx.Response(
            200,
            json={
                "access_token": "access",
                "refresh_token": "refresh",
                "token_type": "bearer",
                "expires_in": 0,  # always stale, so every read refreshes
                "x_refresh_token_expires_in": 86400,
            },
        )

    monkeypatch.setattr(
        "app.connectors.qbo._http_transport", httpx.MockTransport(token_endpoint)
    )
    client = _client(qbo_fixture)
    state = client.post("/integrations/qbo/connect").json()["state"]
    client.get(
        "/integrations/qbo/callback",
        params={"code": "c", "state": state, "realmId": "123456789"},
    )

    stage["refresh_fails"] = True
    with pytest.raises(QBORequestError):
        qbo_access_token(qbo_fixture["tenant_id"])

    with admin_connection() as conn:
        status, health = conn.execute(
            "select status, sync_health from integrations "
            "where tenant_id = %s and provider = 'qbo'",
            (qbo_fixture["tenant_id"],),
        ).fetchone()
    assert status == "error"
    assert health["last_error"], "the failure must be recorded for the sync-health screen"
