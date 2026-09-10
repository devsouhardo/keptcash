"""TDD coverage for the Nylas mail provider (#140): MockTransport only, no live Nylas.

Mirrors test_gmail_oauth.py (role-bearing user + dependency override for the
routes) and test_gmail_send.py (tenant/customer/invoice/case/communication
seeded via admin_connection, transport swapped with httpx.MockTransport).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.auth import CurrentUser, current_user
from app.connectors.gmail_send import send_email
from app.connectors.nylas import nylas_poll
from app.main import app
from app.migrate import run
from app.queue import Job
from app.tenancy import admin_connection, tenant_connection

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

DRAFT = "Subject: Invoice INV-9 is overdue\n\nHi Acme Co,\n\nInvoice INV-9 is overdue.\n"
GRANT_ID = "grant-0001"
AGENT_EMAIL = "ar@keptcash-test.nylas.email"
WEBHOOK_SECRET = "whsec-test"


@pytest.fixture
def nx(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    run(DATABASE_URL)
    ids = {k: uuid4() for k in ("tenant", "user", "role", "customer", "invoice", "case", "comm")}
    key = Fernet.generate_key()
    monkeypatch.setenv("APP_ENCRYPTION_KEY", key.decode())
    monkeypatch.setenv("NYLAS_API_KEY", "nylas-api-key")
    monkeypatch.setenv("NYLAS_CLIENT_ID", "nylas-client-id")
    monkeypatch.setenv("NYLAS_AGENT_DOMAIN", "keptcash-test.nylas.email")
    monkeypatch.setenv("NYLAS_WEBHOOK_SECRET", WEBHOOK_SECRET)
    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, clerk_org_id, name) values (%s, %s, %s)",
            (ids["tenant"], f"org_nylas_{uuid4().hex}", "Nylas Test Tenant"),
        )
        conn.execute(
            "insert into roles (id, tenant_id, clerk_role, name, rank)"
            " values (%s, %s, 'org:manager', 'manager', 20)",
            (ids["role"], ids["tenant"]),
        )
        conn.execute(
            "insert into users (id, tenant_id, clerk_user_id, email, role_id)"
            " values (%s, %s, %s, %s, %s)",
            (
                ids["user"],
                ids["tenant"],
                f"user_nylas_{uuid4().hex}",
                f"nylas-manager-{uuid4().hex}@dev.local",
                ids["role"],
            ),
        )
        conn.execute(
            "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
            " values (%s, %s, 'c-1', 'Acme Co', now())",
            (ids["customer"], ids["tenant"]),
        )
        conn.execute(
            "insert into contacts (tenant_id, customer_id, email, is_billing)"
            " values (%s, %s, 'ap@acme.example', true)",
            (ids["tenant"], ids["customer"]),
        )
        conn.execute(
            """
            insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                  balance_cents, issued_date, due_date, status, synced_at)
            values (%s, %s, %s, 'i-1', 'INV-9', 50000, 50000, %s, %s, 'Open', now())
            """,
            (ids["invoice"], ids["tenant"], ids["customer"], date(2026, 6, 1), date(2026, 7, 1)),
        )
        conn.execute(
            "insert into collection_cases (id, tenant_id, invoice_id, blocker_type,"
            " blocker_confidence) values (%s, %s, %s, 'forgetfulness', 0.8)",
            (ids["case"], ids["tenant"], ids["invoice"]),
        )
        conn.execute(
            "insert into communications (id, tenant_id, case_id, direction, draft_body,"
            " sent_body) values (%s, %s, %s, 'outbound', %s, %s)",
            (ids["comm"], ids["tenant"], ids["case"], DRAFT, DRAFT),
        )
    yield {**ids, "key": key}
    app.dependency_overrides.pop(current_user, None)
    with admin_connection() as conn:
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (ids["tenant"],))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        for table in (
            "jobs",
            "documents",
            "communications",
            "collection_cases",
            "invoices",
            "contacts",
            "customers",
            "integrations",
            "users",
            "roles",
        ):
            conn.execute(f"delete from {table} where tenant_id = %s", (ids["tenant"],))
        conn.execute("delete from tenants where id = %s", (ids["tenant"],))


def _client(nx: dict[str, Any]) -> TestClient:
    app.dependency_overrides[current_user] = lambda: CurrentUser(
        id=nx["user"],
        tenant_id=nx["tenant"],
        clerk_user_id="nylas-manager",
        email="nylas-manager@dev.local",
        clerk_role="org:manager",
    )
    return TestClient(app)


def _store_grant(nx: dict[str, Any], *, kind: str = "agent", email: str = AGENT_EMAIL) -> None:
    blob = Fernet(nx["key"]).encrypt(
        json.dumps(
            {"grant_id": GRANT_ID, "email": email, "kind": kind, "provider": "nylas"}
        ).encode()
    )
    with admin_connection() as conn:
        conn.execute(
            "insert into integrations (tenant_id, provider, oauth_tokens, status)"
            " values (%s, 'nylas', %s, 'connected')",
            (nx["tenant"], blob),
        )


def _stored_grant(nx: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    with admin_connection() as conn:
        row = conn.execute(
            "select status, oauth_tokens from integrations"
            " where tenant_id = %s and provider = 'nylas'",
            (nx["tenant"],),
        ).fetchone()
    assert row is not None
    return row[0], json.loads(Fernet(nx["key"]).decrypt(bytes(row[1])))


def _audit_actions(nx: dict[str, Any]) -> list[str]:
    with admin_connection() as conn:
        return [
            r[0]
            for r in conn.execute(
                "select action from audit_log where tenant_id = %s order by id", (nx["tenant"],)
            ).fetchall()
        ]


def _job(nx: dict[str, Any], kind: str, payload: dict[str, Any]) -> Job:
    now = datetime.now(UTC)
    return Job(
        id=uuid4(),
        tenant_id=nx["tenant"],
        kind=kind,
        payload=payload,
        run_at=now,
        claimed_at=now,
        finished_at=None,
        attempts=1,
        last_error=None,
        status="running",
    )


def _install(monkeypatch: pytest.MonkeyPatch, handler: Any) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def transport(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr("app.connectors.nylas._http_transport", httpx.MockTransport(transport))
    return seen


# ------------------------------------------------------------------ auth


def test_connect_then_callback_stores_an_encrypted_connected_grant(
    nx: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v3/connect/token"
        body = json.loads(request.content)
        assert body["code"] == "one-time-code"
        assert body["client_secret"] == "nylas-api-key"
        return httpx.Response(
            200,
            json={
                "request_id": "r",
                "data": {"grant_id": GRANT_ID, "email": "ap@tenant.example", "provider": "google"},
            },
        )

    _install(monkeypatch, handler)
    client = _client(nx)

    started = client.post("/integrations/nylas/connect", json={"provider": "google"})
    assert started.status_code == 200
    url = started.json()["authorize_url"]
    assert url.startswith("https://api.us.nylas.com/v3/connect/auth?")
    assert "provider=google" in url and "client_id=nylas-client-id" in url
    state = started.json()["state"]

    done = client.get(
        "/integrations/nylas/callback", params={"code": "one-time-code", "state": state}
    )
    assert done.status_code == 200
    assert done.json() == {
        "provider": "nylas",
        "status": "connected",
        "kind": "connected",
        "email": "ap@tenant.example",
    }
    status, grant = _stored_grant(nx)
    assert status == "connected"
    assert grant == {
        "grant_id": GRANT_ID,
        "email": "ap@tenant.example",
        "kind": "connected",
        "provider": "google",
    }
    assert "nylas_connected" in _audit_actions(nx)

    # the state is single-use
    again = client.get(
        "/integrations/nylas/callback", params={"code": "one-time-code", "state": state}
    )
    assert again.status_code == 400


def test_agent_account_creation_stores_a_hosted_grant(
    nx: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        # Find before create: no grant exists for this address yet, so the
        # lookup comes back empty and provisioning proceeds.
        if request.url.path == "/v3/grants":
            assert request.url.params["email"] == AGENT_EMAIL
            return httpx.Response(200, json={"request_id": "r", "data": []})
        assert request.url.path == "/v3/connect/custom"
        assert request.headers["Authorization"] == "Bearer nylas-api-key"
        body = json.loads(request.content)
        assert body["provider"] == "nylas"
        assert body["settings"] == {"email": AGENT_EMAIL}
        return httpx.Response(
            200, json={"request_id": "r", "data": {"id": GRANT_ID, "email": AGENT_EMAIL}}
        )

    _install(monkeypatch, handler)
    response = _client(nx).post(
        "/integrations/nylas/agent-account", json={"local_part": "ar", "name": "Acme AR"}
    )
    assert response.status_code == 200
    assert response.json()["email"] == AGENT_EMAIL
    status, grant = _stored_grant(nx)
    assert status == "connected"
    assert grant["kind"] == "agent" and grant["grant_id"] == GRANT_ID
    assert "nylas_agent_account_created" in _audit_actions(nx)


def test_agent_account_reuses_an_existing_grant_rather_than_burning_another(
    nx: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`POST /v3/connect/custom` is not idempotent: called twice for the same
    address it provisions a SECOND grant. The e2e suite calls this endpoint on
    every run against one fixed mailbox, which exhausted the sandbox org's
    quota (#190) and then made the spec pass on the error branch — silently
    retiring the success path. So the grant is looked up first, and a hit must
    not POST at all."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v3/grants":
            assert request.url.params["email"] == AGENT_EMAIL
            assert request.url.params["grant_status"] == "valid"
            return httpx.Response(
                200,
                json={"request_id": "r", "data": [{"id": GRANT_ID, "email": AGENT_EMAIL}]},
            )
        raise AssertionError(f"a grant already exists; must not call {request.url.path}")

    seen = _install(monkeypatch, handler)
    response = _client(nx).post(
        "/integrations/nylas/agent-account", json={"local_part": "ar", "name": "Acme AR"}
    )

    assert response.status_code == 200
    assert response.json()["email"] == AGENT_EMAIL
    assert [r.url.path for r in seen] == ["/v3/grants"], "must not provision a second grant"
    status, grant = _stored_grant(nx)
    assert status == "connected"
    assert grant["kind"] == "agent" and grant["grant_id"] == GRANT_ID


def test_agent_account_error_repeats_nylas_message(
    nx: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Nylas 4xx carries a human message (plan limit, bad settings); the 502
    detail repeats it so the Integrations card can say why, not just "failed"."""
    _install(
        monkeypatch,
        lambda request: httpx.Response(
            403,
            json={
                "error": {
                    "type": "maximum_number_of_grants_reached",
                    "message": "Maximum number of grants reached for Organization",
                }
            },
        ),
    )
    response = _client(nx).post("/integrations/nylas/agent-account", json={"local_part": "ar"})
    assert response.status_code == 502
    assert "Maximum number of grants reached" in response.json()["detail"]


def test_agent_account_rejects_a_bad_local_part(nx: dict[str, Any]) -> None:
    response = _client(nx).post("/integrations/nylas/agent-account", json={"local_part": "A R!"})
    assert response.status_code == 422


def test_listing_never_exposes_the_grant(nx: dict[str, Any]) -> None:
    _store_grant(nx)
    response = _client(nx).get("/integrations")
    assert response.status_code == 200
    item = next(i for i in response.json()["items"] if i["provider"] == "nylas")
    assert item["status"] == "connected"
    assert GRANT_ID not in json.dumps(item)


# ------------------------------------------------------------------ send


def test_send_email_uses_nylas_when_a_grant_is_connected(
    nx: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _store_grant(nx)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/v3/grants/{GRANT_ID}/messages/send"
        body = json.loads(request.content)
        assert body["to"] == [{"email": "ap@acme.example"}]
        assert body["subject"] == "Invoice INV-9 is overdue"
        assert "Invoice INV-9 is overdue." in body["body"]
        return httpx.Response(
            200, json={"request_id": "r", "data": {"id": "msg-out-1", "thread_id": "thr-1"}}
        )

    seen = _install(monkeypatch, handler)
    monkeypatch.setattr(
        "app.connectors.gmail_send._http_transport",
        httpx.MockTransport(lambda r: httpx.Response(500)),  # Gmail must never be called
    )
    with tenant_connection(nx["tenant"]) as conn:
        send_email(
            conn,
            _job(
                nx,
                "send_email",
                {"case_id": str(nx["case"]), "communication_id": str(nx["comm"])},
            ),
        )
    assert len(seen) == 1
    with admin_connection() as conn:
        row = conn.execute(
            "select gmail_message_id, thread_id from communications where id = %s", (nx["comm"],)
        ).fetchone()
        after = conn.execute(
            "select after from audit_log where tenant_id = %s and action = 'email_sent'",
            (nx["tenant"],),
        ).fetchone()
    assert row == ("msg-out-1", "thr-1")
    assert after is not None and after[0]["mail_provider"] == "nylas"


# --------------------------------------------------------------- receive


def _set_thread(nx: dict[str, Any]) -> None:
    with admin_connection() as conn:
        conn.execute(
            # mail_provider is what nylas_poll selects on: `thread_id` alone cannot
            # identify a Nylas send, because gmail_send populates it for Gmail too.
            "update communications set gmail_message_id = 'msg-out-1', thread_id = 'thr-1',"
            " mail_provider = 'nylas'"
            " where id = %s",
            (nx["comm"],),
        )


def _thread_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == f"/v3/grants/{GRANT_ID}/messages":
        assert request.url.params["thread_id"] == "thr-1"
        return httpx.Response(
            200,
            json={
                "request_id": "r",
                "data": [
                    {
                        "id": "msg-out-1",
                        "thread_id": "thr-1",
                        "from": [{"email": AGENT_EMAIL}],
                        "body": "<p>our own send</p>",
                    },
                    {
                        "id": "msg-in-1",
                        "thread_id": "thr-1",
                        "from": [{"name": "AP", "email": "ap@acme.example"}],
                        "body": "<html><body><p>Paid on <b>Friday</b>.</p></body></html>",
                        "attachments": [
                            {"id": "att-1", "filename": "remittance.txt", "size": 14}
                        ],
                    },
                ],
            },
        )
    if request.url.path == f"/v3/grants/{GRANT_ID}/attachments/att-1/download":
        assert request.url.params["message_id"] == "msg-in-1"
        return httpx.Response(200, content=b"Paid on Friday")
    raise AssertionError(f"unexpected call {request.url}")


def test_poll_stores_the_reply_once_with_its_attachment(
    nx: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _store_grant(nx)
    _set_thread(nx)
    _install(monkeypatch, _thread_handler)

    for _ in range(2):  # the second pass must be a no-op
        with tenant_connection(nx["tenant"]) as conn:
            nylas_poll(conn, _job(nx, "nylas_poll", {}))

    with admin_connection() as conn:
        inbound = conn.execute(
            "select gmail_message_id, thread_id, sent_body from communications"
            " where tenant_id = %s and direction = 'inbound'",
            (nx["tenant"],),
        ).fetchall()
        docs = conn.execute(
            "select filename, content from documents where tenant_id = %s", (nx["tenant"],)
        ).fetchall()
        jobs = conn.execute(
            "select kind from jobs where tenant_id = %s and status = 'queued'", (nx["tenant"],)
        ).fetchall()
    assert inbound == [("msg-in-1", "thr-1", "Paid on Friday.")]
    assert [(f, c.strip()) for f, c in docs] == [("remittance.txt", "Paid on Friday")]
    assert [k for (k,) in jobs] == ["classify_reply"]
    assert _audit_actions(nx).count("reply_ingested") == 1


def test_poll_is_a_no_op_without_a_grant(
    nx: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_thread(nx)
    seen = _install(monkeypatch, _thread_handler)
    with tenant_connection(nx["tenant"]) as conn:
        nylas_poll(conn, _job(nx, "nylas_poll", {}))
    assert seen == []


# --------------------------------------------------------------- webhook


def _signed(body: dict[str, Any]) -> tuple[bytes, dict[str, str]]:
    raw = json.dumps(body).encode()
    sig = hmac.new(WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return raw, {"X-Nylas-Signature": sig, "Content-Type": "application/json"}


def _event(grant_id: str) -> dict[str, Any]:
    return {
        "type": "message.created",
        "data": {"object": {"grant_id": grant_id, "id": "msg-in-1", "thread_id": "thr-1"}},
    }


def test_webhook_answers_the_challenge(nx: dict[str, Any]) -> None:
    response = TestClient(app).get("/webhooks/nylas", params={"challenge": "abc123"})
    assert response.status_code == 200 and response.text == "abc123"


def test_webhook_rejects_a_bad_signature(nx: dict[str, Any]) -> None:
    raw, headers = _signed(_event(GRANT_ID))
    headers["X-Nylas-Signature"] = "0" * 64
    response = TestClient(app).post("/webhooks/nylas", content=raw, headers=headers)
    assert response.status_code == 401


def test_webhook_wakes_the_grants_tenant_poll(nx: dict[str, Any]) -> None:
    _store_grant(nx)
    raw, headers = _signed(_event(GRANT_ID))
    response = TestClient(app).post("/webhooks/nylas", content=raw, headers=headers)
    assert response.status_code == 204
    with admin_connection() as conn:
        jobs = conn.execute(
            "select kind, payload from jobs where tenant_id = %s and status = 'queued'",
            (nx["tenant"],),
        ).fetchall()
    assert jobs == [("nylas_poll", {"grant_id": GRANT_ID})]

    # an unknown grant is ignored, not an error
    raw, headers = _signed(_event("grant-unknown"))
    assert TestClient(app).post("/webhooks/nylas", content=raw, headers=headers).status_code == 204
    with admin_connection() as conn:
        count = conn.execute(
            "select count(*) from jobs where tenant_id = %s", (nx["tenant"],)
        ).fetchone()
    assert count == (1,)
