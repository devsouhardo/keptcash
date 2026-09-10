"""Coverage for the dev-only sandbox connector (`app.connect_sandbox`).

What matters here is that the row it writes is the row the OAuth callback would
have written — the connectors read it back with their own decrypt path, so a
drift in shape would only surface as a live e2e failure — and that a grant too
narrow to use is refused rather than stored.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from cryptography.fernet import Fernet

from app.connectors.oauth import decrypt_tokens
from app.migrate import run
from app.tenancy import admin_connection

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")

GMAIL_SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly "
    "https://www.googleapis.com/auth/gmail.send "
    "https://www.googleapis.com/auth/gmail.modify"
)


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
def dev_tenant(monkeypatch: pytest.MonkeyPatch) -> Iterator[UUID]:
    """A tenant named exactly as `connect_sandbox` looks it up, plus credentials."""

    from app.seed_dev import DEV_ORGANIZATION_NAME

    run(DATABASE_URL)
    tenant_id = uuid4()
    monkeypatch.setenv("APP_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("QBO_ENVIRONMENT", "sandbox")
    monkeypatch.setenv("QBO_CLIENT_ID", "qbo-client")
    monkeypatch.setenv("QBO_CLIENT_SECRET", "qbo-secret")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "google-client")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "google-secret")
    monkeypatch.setenv("E2E_QBO_REFRESH_TOKEN", "qbo-refresh")
    monkeypatch.setenv("E2E_QBO_SANDBOX_REALM_ID", "sandbox-realm-123")
    monkeypatch.setenv("E2E_GMAIL_TEST_REFRESH_TOKEN", "gmail-refresh")
    monkeypatch.setenv("E2E_GMAIL_TEST_ADDRESS", "keptcash.test@gmail.com")
    monkeypatch.setenv("NYLAS_API_KEY", "nylas-key")
    monkeypatch.setenv("NYLAS_AGENT_DOMAIN", "agents.keptcash.test")

    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, name) values (%s, %s)",
            (tenant_id, DEV_ORGANIZATION_NAME),
        )
    yield tenant_id
    # Only the integration goes: `audit_log` is append-only (golden rule 5) and
    # carries an FK to `tenants`, so a tenant that has recorded an event cannot
    # be deleted at all. Each test uses a fresh uuid4 tenant, so the leftover
    # row collides with nothing.
    with admin_connection() as conn:
        conn.execute("delete from integrations where tenant_id = %s", (tenant_id,))


def _token_transport(payload: dict[str, object]) -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(200, json=payload))


def _nylas_transport(status: int, data: dict[str, object]) -> httpx.MockTransport:
    """Nylas wraps every response in `{"request_id", "data": ...}`.

    `connect_nylas` looks up an existing grant (`GET /v3/grants`) before
    creating one, so this answers that lookup with no matches — an empty
    list envelope — and reserves `status`/`data` for the create call
    (`POST /v3/connect/custom`), exactly as before this lookup existed.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(status, json={"data": data})

    return httpx.MockTransport(handler)


def _stored(tenant_id: UUID, provider: str) -> tuple[str, dict[str, object]]:
    with admin_connection() as conn:
        row = conn.execute(
            "select status, oauth_tokens from integrations where tenant_id = %s and provider = %s",
            (tenant_id, provider),
        ).fetchone()
    assert row is not None, f"no {provider} integration was stored"
    return row[0], decrypt_tokens(bytes(row[1]), provider)


def test_connect_qbo_stores_the_realm_the_connectors_read_back(
    dev_tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import connect_sandbox

    monkeypatch.setattr(
        "app.connectors.qbo._http_transport",
        _token_transport(
            {
                "access_token": "qbo-access",
                "refresh_token": "qbo-refresh-rotated",
                "expires_in": 3600,
                "x_refresh_token_expires_in": 8_670_000,
            }
        ),
    )

    assert connect_sandbox.connect_qbo(dev_tenant) == "sandbox-realm-123"

    status, tokens = _stored(dev_tenant, "qbo")
    assert status == "connected"
    # `qbo_access_token()` reads exactly these keys; without realm_id every
    # sync request would be built against no company at all.
    assert tokens["access_token"] == "qbo-access"
    assert tokens["refresh_token"] == "qbo-refresh-rotated"
    assert tokens["realm_id"] == "sandbox-realm-123"
    assert "expires_at" in tokens


def test_connect_gmail_carries_the_refresh_token_google_omits(
    dev_tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Google returns no refresh_token on a refresh, only on first consent.

    Storing the response verbatim would make the connection single-use: the
    next refresh would have nothing to present.
    """

    from app import connect_sandbox

    monkeypatch.setattr(
        "app.connectors.gmail._http_transport",
        _token_transport(
            {"access_token": "gmail-access", "expires_in": 3600, "scope": GMAIL_SCOPES}
        ),
    )

    connect_sandbox.connect_gmail(dev_tenant)

    status, tokens = _stored(dev_tenant, "gmail")
    assert status == "connected"
    assert tokens["access_token"] == "gmail-access"
    assert tokens["refresh_token"] == "gmail-refresh"


def test_connect_gmail_refuses_a_grant_missing_a_required_scope(
    dev_tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A half-connected mailbox makes the live specs fail confusingly.

    The OAuth callback stores that as `status = 'error'` so the sync-health
    screen can explain it; here the whole point is a usable connection, so it
    is a hard stop and nothing is written.
    """

    from app import connect_sandbox

    monkeypatch.setattr(
        "app.connectors.gmail._http_transport",
        _token_transport(
            {
                "access_token": "gmail-access",
                "expires_in": 3600,
                "scope": "https://www.googleapis.com/auth/gmail.readonly",
            }
        ),
    )

    with pytest.raises(connect_sandbox.SandboxConnectError) as excinfo:
        connect_sandbox.connect_gmail(dev_tenant)

    assert "gmail.send" in str(excinfo.value)
    with admin_connection() as conn:
        row = conn.execute(
            "select 1 from integrations where tenant_id = %s and provider = 'gmail'",
            (dev_tenant,),
        ).fetchone()
    assert row is None, "a grant that cannot send must not be stored as a connection"


def test_connect_nylas_stores_the_agent_grant_the_connector_reads_back(
    dev_tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import connect_sandbox

    monkeypatch.setattr(
        "app.connectors.nylas._http_transport",
        _nylas_transport(200, {"id": "grant-abc123", "email": "irrelevant@example.com"}),
    )

    email = connect_sandbox.connect_nylas(dev_tenant)

    assert email == "keptcash-e2e@agents.keptcash.test"
    status, tokens = _stored(dev_tenant, "nylas")
    assert status == "connected"
    # `nylas_grant()` reads exactly this key; the connector's own send/poll
    # calls hit `/v3/grants/{grant_id}/...` with it.
    assert tokens["grant_id"] == "grant-abc123"
    assert tokens["email"] == "keptcash-e2e@agents.keptcash.test"
    assert tokens["kind"] == "agent"
    # services.spec.ts:98 reads sync_health.email straight off the row, exactly
    # as the OAuth callback (nylas._save_grant) sets it.
    with admin_connection() as conn:
        sync_health = conn.execute(
            "select sync_health from integrations where tenant_id = %s and provider = 'nylas'",
            (dev_tenant,),
        ).fetchone()[0]
    assert sync_health["email"] == "keptcash-e2e@agents.keptcash.test"


def test_connect_nylas_honors_a_configured_local_part(
    dev_tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import connect_sandbox

    monkeypatch.setenv("E2E_NYLAS_LOCAL_PART", "ar-bot")
    monkeypatch.setattr(
        "app.connectors.nylas._http_transport",
        _nylas_transport(200, {"id": "grant-xyz"}),
    )

    assert connect_sandbox.connect_nylas(dev_tenant) == "ar-bot@agents.keptcash.test"


def test_connect_nylas_refuses_a_failed_response(
    dev_tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed agent-account call must not be swallowed into a silent skip."""

    from app import connect_sandbox

    monkeypatch.setattr(
        "app.connectors.nylas._http_transport",
        httpx.MockTransport(
            lambda request: httpx.Response(
                422, json={"error": {"message": "domain not verified"}}
            )
        ),
    )

    with pytest.raises(connect_sandbox.SandboxConnectError) as excinfo:
        connect_sandbox.connect_nylas(dev_tenant)

    assert "domain not verified" in str(excinfo.value)
    with admin_connection() as conn:
        row = conn.execute(
            "select 1 from integrations where tenant_id = %s and provider = 'nylas'",
            (dev_tenant,),
        ).fetchone()
    assert row is None


def test_connect_nylas_refuses_a_response_missing_a_grant_id(
    dev_tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import connect_sandbox

    monkeypatch.setattr(
        "app.connectors.nylas._http_transport",
        _nylas_transport(200, {"email": "keptcash-e2e@agents.keptcash.test"}),
    )

    with pytest.raises(connect_sandbox.SandboxConnectError) as excinfo:
        connect_sandbox.connect_nylas(dev_tenant)

    assert "omitted an id" in str(excinfo.value)


def test_connect_nylas_reuses_an_existing_grant_for_the_target_email(
    dev_tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#190: three sandbox CI runs with the same fixed local_part each hit the
    org's grant quota, contradicting `create_agent_account`'s "idempotent on
    retry" comment. This is the fix — an existing grant is found and reused,
    and no `POST /v3/connect/custom` (which would consume another grant slot)
    is made at all.
    """

    from app import connect_sandbox

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if request.method == "GET":
            assert request.url.params["email"] == "keptcash-e2e@agents.keptcash.test"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "grant-existing",
                            "email": "keptcash-e2e@agents.keptcash.test",
                            "grant_status": "valid",
                        }
                    ]
                },
            )
        raise AssertionError("must not create a new grant when one already exists")

    monkeypatch.setattr("app.connectors.nylas._http_transport", httpx.MockTransport(handler))

    email = connect_sandbox.connect_nylas(dev_tenant)

    assert email == "keptcash-e2e@agents.keptcash.test"
    assert calls == ["GET"]
    _status, tokens = _stored(dev_tenant, "nylas")
    assert tokens["grant_id"] == "grant-existing"


def test_connect_nylas_creates_when_no_existing_grant_is_found(
    dev_tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lookup misses (empty list) → the create call still runs, same as
    before this find-before-create lookup existed.
    """

    from app import connect_sandbox

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json={"data": {"id": "grant-fresh"}})

    monkeypatch.setattr("app.connectors.nylas._http_transport", httpx.MockTransport(handler))

    email = connect_sandbox.connect_nylas(dev_tenant)

    assert calls == ["GET", "POST"]
    assert email == "keptcash-e2e@agents.keptcash.test"
    _status, tokens = _stored(dev_tenant, "nylas")
    assert tokens["grant_id"] == "grant-fresh"


def test_connect_nylas_refuses_when_the_grant_lookup_fails(
    dev_tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A broken lookup must hard-fail, not silently fall back to create:
    falling back is the exact behavior that burned through the org's grant
    quota in the first place (#190), so a lookup failure is treated the same
    as a create failure — refused, nothing stored.
    """

    from app import connect_sandbox

    monkeypatch.setattr(
        "app.connectors.nylas._http_transport",
        httpx.MockTransport(
            lambda request: httpx.Response(500, json={"error": {"message": "internal error"}})
        ),
    )

    with pytest.raises(connect_sandbox.SandboxConnectError) as excinfo:
        connect_sandbox.connect_nylas(dev_tenant)

    assert "internal error" in str(excinfo.value)
    with admin_connection() as conn:
        row = conn.execute(
            "select 1 from integrations where tenant_id = %s and provider = 'nylas'",
            (dev_tenant,),
        ).fetchone()
    assert row is None


def test_connect_sandbox_names_the_missing_credential(
    dev_tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app import connect_sandbox

    monkeypatch.delenv("E2E_QBO_REFRESH_TOKEN", raising=False)

    with pytest.raises(connect_sandbox.SandboxConnectError) as excinfo:
        connect_sandbox.connect_qbo(dev_tenant)

    assert "E2E_QBO_REFRESH_TOKEN" in str(excinfo.value)


def test_reconnecting_replaces_the_stored_credential(
    dev_tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`db-reset` aside, the common case is re-running against a live row."""

    from app import connect_sandbox

    for access in ("qbo-access-first", "qbo-access-second"):
        monkeypatch.setattr(
            "app.connectors.qbo._http_transport",
            _token_transport(
                {
                    "access_token": access,
                    "refresh_token": "qbo-refresh",
                    "expires_in": 3600,
                    "x_refresh_token_expires_in": 8_670_000,
                }
            ),
        )
        connect_sandbox.connect_qbo(dev_tenant)

    with admin_connection() as conn:
        count = conn.execute(
            "select count(*) from integrations where tenant_id = %s and provider = 'qbo'",
            (dev_tenant,),
        ).fetchone()[0]
    assert count == 1
    _status, tokens = _stored(dev_tenant, "qbo")
    assert tokens["access_token"] == "qbo-access-second"


def test_seed_gmail_case_creates_an_awaiting_approval_draft_to_the_billing_contact(
    dev_tenant: UUID,
) -> None:
    from app import connect_sandbox

    case_id = connect_sandbox.seed_gmail_case(dev_tenant, "keptcash.test@gmail.com")

    with admin_connection() as conn:
        state = conn.execute(
            "select state from collection_cases where id = %s and tenant_id = %s",
            (case_id, dev_tenant),
        ).fetchone()
        assert state is not None
        assert state[0] == "AWAITING_APPROVAL"

        draft = conn.execute(
            """
            select draft_body, sent_body from communications
            where case_id = %s and direction = 'outbound'
            """,
            (case_id,),
        ).fetchone()
        assert draft is not None
        draft_body, sent_body = draft
        assert sent_body is None
        assert "E2E-GMAIL-1" in draft_body

        contact = conn.execute(
            """
            select is_billing from contacts c
            join invoices i on i.customer_id = c.customer_id
            join collection_cases cc on cc.invoice_id = i.id
            where cc.id = %s and c.email = %s
            """,
            (case_id, "keptcash.test@gmail.com"),
        ).fetchone()
        assert contact is not None
        assert contact[0] is True


def test_connection_is_encrypted_at_rest(
    dev_tenant: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refresh token must never be readable straight off the column."""

    from app import connect_sandbox

    monkeypatch.setattr(
        "app.connectors.qbo._http_transport",
        _token_transport(
            {
                "access_token": "qbo-access",
                "refresh_token": "super-secret-refresh",
                "expires_in": 3600,
                "x_refresh_token_expires_in": 8_670_000,
            }
        ),
    )
    connect_sandbox.connect_qbo(dev_tenant)

    with admin_connection() as conn:
        blob = bytes(
            conn.execute(
                "select oauth_tokens from integrations "
                "where tenant_id = %s and provider = 'qbo'",
                (dev_tenant,),
            ).fetchone()[0]
        )
    assert b"super-secret-refresh" not in blob
    assert json.loads(json.dumps(decrypt_tokens(blob, "qbo")))["refresh_token"] == (
        "super-secret-refresh"
    )
