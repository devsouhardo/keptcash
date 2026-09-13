"""TDD coverage for the Gmail OAuth connector.

Mirrors test_qbo_oauth.py: a MockTransport stands in for Google's token
endpoint so the whole authorization-code dance is exercised without touching a
real mailbox.  Credentials must only ever reach the database as a Fernet blob —
several assertions below check the raw bytes for plaintext.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from uuid import uuid4

import httpx
import psycopg
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.auth import CurrentUser, current_user
from app.connectors.gmail import GMAIL_SCOPES, GmailRequestError, gmail_access_token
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
def gmail_fixture(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, object]]:
    run(DATABASE_URL)
    tenant_id = uuid4()
    user_id = uuid4()
    role_id = uuid4()
    encryption_key = Fernet.generate_key()
    monkeypatch.setenv("APP_ENCRYPTION_KEY", encryption_key.decode())
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "google-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "google-client-secret")
    monkeypatch.setenv("GMAIL_REDIRECT_URI", "http://localhost:8000/integrations/gmail/callback")

    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, clerk_org_id, name) values (%s, %s, %s)",
            (tenant_id, f"org_gmail_{uuid4().hex}", "Gmail OAuth Test Tenant"),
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
            (
                user_id,
                tenant_id,
                f"user_gmail_{uuid4().hex}",
                f"gmail-admin-{uuid4().hex}@dev.local",
                role_id,
            ),
        )

    yield {"tenant_id": tenant_id, "user_id": user_id, "encryption_key": encryption_key}

    app.dependency_overrides.pop(current_user, None)
    with admin_connection() as conn:
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        conn.execute("delete from integrations where tenant_id = %s", (tenant_id,))
        conn.execute("delete from notifications where tenant_id = %s", (tenant_id,))
        conn.execute("delete from users where tenant_id = %s", (tenant_id,))
        conn.execute("delete from roles where tenant_id = %s", (tenant_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


def _client(fixture: dict[str, object]) -> TestClient:
    app.dependency_overrides[current_user] = lambda: CurrentUser(
        id=fixture["user_id"],
        tenant_id=fixture["tenant_id"],
        clerk_user_id="gmail-admin",
        email="gmail-admin@dev.local",
        clerk_role="org:admin",
    )
    return TestClient(app)


def _form(request: httpx.Request) -> dict[str, str]:
    return {
        pair.split("=", 1)[0]: pair.split("=", 1)[1]
        for pair in request.content.decode().split("&")
    }


def _granted(*scopes: str) -> str:
    return "%20".join(scopes)


def _stored(tenant_id: object) -> tuple[bytes, str, dict]:
    with admin_connection() as conn:
        blob, status, health = conn.execute(
            """
            select oauth_tokens, status, sync_health
            from integrations
            where tenant_id = %s and provider = 'gmail'
            """,
            (tenant_id,),
        ).fetchone()
    return bytes(blob), status, health


def test_connect_requests_exactly_the_three_gmail_scopes_offline(
    gmail_fixture: dict[str, object],
) -> None:
    response = _client(gmail_fixture).post("/integrations/gmail/connect")
    assert response.status_code == 200

    url = httpx.URL(response.json()["authorize_url"])
    assert url.host == "accounts.google.com"
    assert url.params["response_type"] == "code"
    assert url.params["state"] == response.json()["state"]
    # Offline access is what yields a refresh token at all.
    assert url.params["access_type"] == "offline"

    requested = url.params["scope"].split(" ")
    assert sorted(requested) == sorted(GMAIL_SCOPES)
    assert set(GMAIL_SCOPES) == {
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.send",
        "https://www.googleapis.com/auth/gmail.modify",
    }
    # Never ask for full-mailbox or account-wide access.
    assert not any("mail.google.com" in scope for scope in requested)


def test_callback_stores_an_encrypted_blob_and_refresh_rotates_it(
    gmail_fixture: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, str]] = []

    def token_endpoint(request: httpx.Request) -> httpx.Response:
        values = _form(request)
        calls.append(values)
        if values["grant_type"] == "authorization_code":
            return httpx.Response(
                200,
                json={
                    "access_token": "gmail-access-initial",
                    "refresh_token": "gmail-refresh-initial",
                    "token_type": "Bearer",
                    "expires_in": 0,  # already expired, so the next read refreshes
                    "scope": _granted(*GMAIL_SCOPES).replace("%20", " "),
                },
            )
        return httpx.Response(
            200,
            json={
                "access_token": "gmail-access-refreshed",
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": _granted(*GMAIL_SCOPES).replace("%20", " "),
            },
        )

    monkeypatch.setattr(
        "app.connectors.gmail._http_transport", httpx.MockTransport(token_endpoint)
    )
    client = _client(gmail_fixture)
    state = client.post("/integrations/gmail/connect").json()["state"]

    callback = client.get(
        "/integrations/gmail/callback", params={"code": "auth-code", "state": state}
    )
    assert callback.status_code == 200
    assert callback.json() == {"provider": "gmail", "status": "connected"}

    blob, status, _ = _stored(gmail_fixture["tenant_id"])
    assert status == "connected"
    # The blob must be ciphertext: no token text may be recoverable from it.
    assert b"gmail-access-initial" not in blob
    assert b"gmail-refresh-initial" not in blob
    decrypted = json.loads(Fernet(gmail_fixture["encryption_key"]).decrypt(blob))
    assert decrypted["access_token"] == "gmail-access-initial"
    assert decrypted["refresh_token"] == "gmail-refresh-initial"

    # The stored access token is already expired, so this must refresh centrally.
    assert gmail_access_token(gmail_fixture["tenant_id"]) == "gmail-access-refreshed"
    assert calls[-1]["grant_type"] == "refresh_token"

    refreshed_blob, _, _ = _stored(gmail_fixture["tenant_id"])
    rotated = json.loads(Fernet(gmail_fixture["encryption_key"]).decrypt(refreshed_blob))
    assert rotated["access_token"] == "gmail-access-refreshed"
    # Google omits refresh_token on refresh; the original must survive.
    assert rotated["refresh_token"] == "gmail-refresh-initial"

    # A second read is served from storage without another network call.
    before = len(calls)
    assert gmail_access_token(gmail_fixture["tenant_id"]) == "gmail-access-refreshed"
    assert len(calls) == before


def test_state_mismatch_is_rejected_and_stores_nothing(
    gmail_fixture: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    def token_endpoint(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("token endpoint must not be reached on a bad state")

    monkeypatch.setattr(
        "app.connectors.gmail._http_transport", httpx.MockTransport(token_endpoint)
    )
    client = _client(gmail_fixture)
    client.post("/integrations/gmail/connect")

    response = client.get(
        "/integrations/gmail/callback", params={"code": "auth-code", "state": "forged"}
    )
    assert response.status_code == 400

    with admin_connection() as conn:
        row = conn.execute(
            "select 1 from integrations where tenant_id = %s and provider = 'gmail'",
            (gmail_fixture["tenant_id"],),
        ).fetchone()
    assert row is None


def test_a_state_cannot_be_replayed(
    gmail_fixture: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    def token_endpoint(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "access_token": "a",
                "refresh_token": "r",
                "expires_in": 3600,
                "scope": _granted(*GMAIL_SCOPES).replace("%20", " "),
            },
        )

    monkeypatch.setattr(
        "app.connectors.gmail._http_transport", httpx.MockTransport(token_endpoint)
    )
    client = _client(gmail_fixture)
    state = client.post("/integrations/gmail/connect").json()["state"]

    assert client.get(
        "/integrations/gmail/callback", params={"code": "c", "state": state}
    ).status_code == 200
    assert client.get(
        "/integrations/gmail/callback", params={"code": "c", "state": state}
    ).status_code == 400


def test_a_grant_missing_scopes_lands_as_error_with_a_clear_message(
    gmail_fixture: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    def token_endpoint(request: httpx.Request) -> httpx.Response:
        # The user unticked "send" on Google's consent screen.
        return httpx.Response(
            200,
            json={
                "access_token": "partial-access",
                "refresh_token": "partial-refresh",
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": (
                    "https://www.googleapis.com/auth/gmail.readonly "
                    "https://www.googleapis.com/auth/gmail.modify"
                ),
            },
        )

    monkeypatch.setattr(
        "app.connectors.gmail._http_transport", httpx.MockTransport(token_endpoint)
    )
    client = _client(gmail_fixture)
    state = client.post("/integrations/gmail/connect").json()["state"]

    response = client.get(
        "/integrations/gmail/callback", params={"code": "auth-code", "state": state}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "error"
    assert body["missing_scopes"] == ["https://www.googleapis.com/auth/gmail.send"]

    blob, status, health = _stored(gmail_fixture["tenant_id"])
    assert status == "error"
    # The sync-health screen (#14) renders last_error verbatim, so it has to
    # name the missing scope and be readable by a human.
    assert "gmail.send" in health["last_error"]
    assert "scope" in health["last_error"].lower()
    # Even a partial grant is the tenant's credential: still never plaintext.
    assert b"partial-refresh" not in blob

    # A connector that is in error must not hand out an access token.
    with pytest.raises(GmailRequestError, match="not active"):
        gmail_access_token(gmail_fixture["tenant_id"])


def test_gmail_health_appears_in_the_integrations_list(
    gmail_fixture: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    def token_endpoint(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "access_token": "a",
                "refresh_token": "r",
                "expires_in": 3600,
                "scope": _granted(*GMAIL_SCOPES).replace("%20", " "),
            },
        )

    monkeypatch.setattr(
        "app.connectors.gmail._http_transport", httpx.MockTransport(token_endpoint)
    )
    client = _client(gmail_fixture)
    state = client.post("/integrations/gmail/connect").json()["state"]
    client.get("/integrations/gmail/callback", params={"code": "c", "state": state})

    items = client.get("/integrations").json()["items"]
    gmail = next(item for item in items if item["provider"] == "gmail")
    assert gmail["status"] == "connected"
    assert "sync_health" in gmail
    # Credentials must never surface through the API.
    assert "oauth_tokens" not in gmail


def test_a_failed_refresh_marks_the_integration_as_error(
    gmail_fixture: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A revoked or expired grant must stop looking healthy.

    Google expires refresh tokens after ~7 days while the consent screen is in
    Testing mode, so this is the ordinary end of a dev connection, not an edge
    case.  Until the row says `error`, the sync-health screen (#14) reports a
    connection that cannot actually send.
    """

    stage = {"refresh_fails": False}

    def token_endpoint(request: httpx.Request) -> httpx.Response:
        values = _form(request)
        if values["grant_type"] == "refresh_token":
            if stage["refresh_fails"]:
                return httpx.Response(
                    400,
                    json={
                        "error": "invalid_grant",
                        "error_description": "Token has been expired or revoked.",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "access_token": "fresh",
                    "expires_in": 3600,
                    "scope": _granted(*GMAIL_SCOPES).replace("%20", " "),
                },
            )
        return httpx.Response(
            200,
            json={
                "access_token": "initial",
                "refresh_token": "refresh-initial",
                "expires_in": 0,  # already expired, so every read refreshes
                "scope": _granted(*GMAIL_SCOPES).replace("%20", " "),
            },
        )

    monkeypatch.setattr(
        "app.connectors.gmail._http_transport", httpx.MockTransport(token_endpoint)
    )
    client = _client(gmail_fixture)
    state = client.post("/integrations/gmail/connect").json()["state"]
    client.get("/integrations/gmail/callback", params={"code": "c", "state": state})

    _, status, _ = _stored(gmail_fixture["tenant_id"])
    assert status == "connected"

    stage["refresh_fails"] = True
    with pytest.raises(GmailRequestError):
        gmail_access_token(gmail_fixture["tenant_id"])

    _, status, health = _stored(gmail_fixture["tenant_id"])
    assert status == "error"
    assert health["last_error"], "the failure must be recorded for the sync-health screen"
    assert "refresh" in health["last_error"].lower()

    # And the connector must refuse to serve a token from an errored row.
    with pytest.raises(GmailRequestError, match="not active"):
        gmail_access_token(gmail_fixture["tenant_id"])
