"""TDD coverage for Gmail bounce detection (#53, part 2 of #24): MockTransport only,
no live mailbox.

Mirrors test_gmail_send.py's fixture shape (tenant + customer + invoice seeded via
admin_connection, transport swapped with httpx.MockTransport). The case is walked to
CONTACTED via transition() (never a direct state= insert, per golden rule 4) before a
bounce for its one outbound communication is scanned in.
"""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from cryptography.fernet import Fernet

from app.engine.state import SYSTEM, Event, transition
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
ORIGINAL_MESSAGE_ID = "gmail-msg-abc"
BILLING_EMAIL = "billing@acme-co.example"


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def _dsn_message(
    *,
    bounce_id: str,
    thread_id: str,
    failed_recipient: str = BILLING_EMAIL,
    via_header: bool = False,
) -> dict[str, Any]:
    """Build a Gmail `users.messages.get` (format=full) response for a DSN."""

    headers = [
        {"name": "From", "value": "Mail Delivery Subsystem <mailer-daemon@googlemail.com>"},
        {"name": "Subject", "value": "Delivery Status Notification (Failure)"},
    ]
    if via_header:
        headers.append({"name": "X-Failed-Recipients", "value": failed_recipient})

    delivery_status = (
        "Reporting-MTA: dns; googlemail.com\n"
        f"Final-Recipient: rfc822; {failed_recipient}\n"
        "Action: failed\n"
        "Status: 5.1.1\n"
    )
    parts = [
        {"mimeType": "text/plain", "body": {"data": _b64("Your message could not be delivered.")}},
    ]
    if not via_header:
        parts.append(
            {"mimeType": "message/delivery-status", "body": {"data": _b64(delivery_status)}}
        )

    return {
        "id": bounce_id,
        "threadId": thread_id,
        "payload": {"mimeType": "multipart/report", "headers": headers, "parts": parts},
    }


@pytest.fixture
def bf(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    run(DATABASE_URL)
    tenant_id = uuid4()
    customer_id = uuid4()
    invoice_id = uuid4()
    case_id = uuid4()
    comm_id = uuid4()
    contact_id = uuid4()

    encryption_key = Fernet.generate_key()
    monkeypatch.setenv("APP_ENCRYPTION_KEY", encryption_key.decode())
    expires_at = datetime.now(UTC) + timedelta(hours=1)
    token_blob = Fernet(encryption_key).encrypt(
        json.dumps(
            {
                "access_token": "sandbox-gmail-access-token",
                "refresh_token": "sandbox-gmail-refresh-token",
                "token_type": "Bearer",
                "expires_at": expires_at.isoformat(),
                "scope": "https://www.googleapis.com/auth/gmail.readonly",
            }
        ).encode()
    )

    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, name) values (%s, %s)",
            (tenant_id, "Gmail Bounce Test Tenant"),
        )
        conn.execute(
            "insert into integrations (tenant_id, provider, oauth_tokens, status)"
            " values (%s, 'gmail', %s, 'connected')",
            (tenant_id, token_blob),
        )
        conn.execute(
            "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
            " values (%s, %s, 'c-1', 'Acme Co', now())",
            (customer_id, tenant_id),
        )
        conn.execute(
            """
            insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                  balance_cents, issued_date, due_date, status, synced_at)
            values (%s, %s, %s, 'i-1', 'INV-9', 50000, 50000, %s, %s, 'Open', now())
            """,
            (invoice_id, tenant_id, customer_id, date(2026, 6, 1), date(2026, 7, 1)),
        )
        conn.execute(
            "insert into contacts (id, tenant_id, customer_id, email, is_billing)"
            " values (%s, %s, %s, %s, true)",
            (contact_id, tenant_id, customer_id, BILLING_EMAIL),
        )
        conn.execute(
            "insert into collection_cases (id, tenant_id, invoice_id, blocker_type,"
            " blocker_confidence) values (%s, %s, %s, 'forgetfulness', 0.8)",
            (case_id, tenant_id, invoice_id),
        )
        conn.execute(
            "insert into communications (id, tenant_id, case_id, direction, draft_body,"
            " sent_body, gmail_message_id) values (%s, %s, %s, 'outbound', %s, %s, %s)",
            (comm_id, tenant_id, case_id, DRAFT, DRAFT, ORIGINAL_MESSAGE_ID),
        )

    with tenant_connection(tenant_id) as conn:
        transition(conn, case_id, Event.DIAGNOSED, actor=SYSTEM)
        transition(conn, case_id, Event.DRAFT_READY, actor=SYSTEM)
        transition(conn, case_id, Event.SENT, actor=SYSTEM)

    with admin_connection() as conn:
        # Clear the setup transitions' own audit rows so tests assert only on
        # what scan_bounces itself writes.
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")

    yield {
        "tenant_id": tenant_id,
        "customer_id": customer_id,
        "case_id": case_id,
        "comm_id": comm_id,
        "contact_id": contact_id,
    }

    with admin_connection() as conn:
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        for table in (
            "jobs",
            "communications",
            "collection_cases",
            "invoices",
            "contacts",
            "customers",
            "integrations",
        ):
            conn.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


def _job(tenant_id: UUID) -> Job:
    return Job(
        id=uuid4(),
        tenant_id=tenant_id,
        kind="scan_bounces",
        payload={},
        run_at=datetime.now(UTC),
        claimed_at=datetime.now(UTC),
        finished_at=None,
        attempts=1,
        last_error=None,
        status="running",
    )


def _case_state(case_id: UUID) -> str:
    with admin_connection() as conn:
        row = conn.execute(
            "select state from collection_cases where id = %s", (case_id,)
        ).fetchone()
    assert row is not None
    return row[0]


def _communication(comm_id: UUID) -> tuple[Any, ...]:
    with admin_connection() as conn:
        row = conn.execute(
            "select bounced_at from communications where id = %s", (comm_id,)
        ).fetchone()
    assert row is not None
    return row


def _contact_bounced_at(contact_id: UUID) -> Any:
    with admin_connection() as conn:
        row = conn.execute(
            "select bounced_at from contacts where id = %s", (contact_id,)
        ).fetchone()
    assert row is not None
    return row[0]


def _audit_rows(tenant_id: UUID) -> list[tuple[str, dict[str, Any] | None]]:
    with admin_connection() as conn:
        return conn.execute(
            "select action, after from audit_log where tenant_id = %s order by id",
            (tenant_id,),
        ).fetchall()


def _integration_last_sync_at(tenant_id: UUID) -> Any:
    with admin_connection() as conn:
        row = conn.execute(
            "select last_sync_at from integrations where tenant_id = %s and provider = 'gmail'",
            (tenant_id,),
        ).fetchone()
    assert row is not None
    return row[0]


def _list_response(message_ids: list[str]) -> httpx.Response:
    return httpx.Response(200, json={"messages": [{"id": m} for m in message_ids]})


def test_scan_bounces_is_registered_with_the_worker() -> None:
    from app.connectors.gmail_bounce import scan_bounces
    from app.worker import HANDLERS, RECURRING

    assert HANDLERS["scan_bounces"] is scan_bounces
    assert RECURRING["scan_bounces"] == timedelta(minutes=10)


def test_scan_bounces_flags_contact_escalates_case_and_marks_communication(
    bf: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.gmail_bounce import scan_bounces

    tenant_id, case_id, comm_id, contact_id = (
        bf["tenant_id"],
        bf["case_id"],
        bf["comm_id"],
        bf["contact_id"],
    )

    def endpoint(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        assert request.headers.get("Authorization") == "Bearer sandbox-gmail-access-token"
        if path == "/gmail/v1/users/me/messages":
            assert "from:mailer-daemon" in request.url.params["q"]
            return _list_response(["bounce-1"])
        if path == "/gmail/v1/users/me/messages/bounce-1":
            assert request.url.params["format"] == "full"
            return httpx.Response(
                200, json=_dsn_message(bounce_id="bounce-1", thread_id=ORIGINAL_MESSAGE_ID)
            )
        raise AssertionError(f"unexpected Gmail request: {path}")

    monkeypatch.setattr(
        "app.connectors.gmail_bounce._http_transport", httpx.MockTransport(endpoint)
    )

    with tenant_connection(tenant_id) as conn:
        scan_bounces(conn, _job(tenant_id))

    (bounced_at,) = _communication(comm_id)
    assert bounced_at is not None
    assert _contact_bounced_at(contact_id) is not None
    assert _case_state(case_id) == "HUMAN_REVIEW"

    actions = [a for a, _ in _audit_rows(tenant_id)]
    assert "bounce_detected" in actions
    assert "contact_bounced" in actions
    assert "case_transition" in actions

    transition_audit = next(
        after for action, after in _audit_rows(tenant_id) if action == "case_transition"
    )
    assert transition_audit == {"state": "HUMAN_REVIEW", "event": "ESCALATE"}

    assert _integration_last_sync_at(tenant_id) is not None


def test_scan_bounces_matches_via_x_failed_recipients_header(
    bf: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.gmail_bounce import scan_bounces

    tenant_id, comm_id = bf["tenant_id"], bf["comm_id"]

    def endpoint(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/gmail/v1/users/me/messages":
            return _list_response(["bounce-1"])
        if path == "/gmail/v1/users/me/messages/bounce-1":
            return httpx.Response(
                200,
                json=_dsn_message(
                    bounce_id="bounce-1", thread_id=ORIGINAL_MESSAGE_ID, via_header=True
                ),
            )
        raise AssertionError(f"unexpected Gmail request: {path}")

    monkeypatch.setattr(
        "app.connectors.gmail_bounce._http_transport", httpx.MockTransport(endpoint)
    )

    with tenant_connection(tenant_id) as conn:
        scan_bounces(conn, _job(tenant_id))

    (bounced_at,) = _communication(comm_id)
    assert bounced_at is not None


def test_scan_bounces_ignores_an_unrelated_bounce(
    bf: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.gmail_bounce import scan_bounces

    tenant_id, case_id, comm_id = bf["tenant_id"], bf["case_id"], bf["comm_id"]

    def endpoint(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/gmail/v1/users/me/messages":
            return _list_response(["bounce-2"])
        if path == "/gmail/v1/users/me/messages/bounce-2":
            return httpx.Response(
                200, json=_dsn_message(bounce_id="bounce-2", thread_id="some-other-thread")
            )
        raise AssertionError(f"unexpected Gmail request: {path}")

    monkeypatch.setattr(
        "app.connectors.gmail_bounce._http_transport", httpx.MockTransport(endpoint)
    )

    with tenant_connection(tenant_id) as conn:
        scan_bounces(conn, _job(tenant_id))

    (bounced_at,) = _communication(comm_id)
    assert bounced_at is None
    assert _case_state(case_id) == "CONTACTED"
    assert _audit_rows(tenant_id) == []


def test_scan_bounces_rescan_is_idempotent(
    bf: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.gmail_bounce import scan_bounces

    tenant_id, case_id, comm_id = bf["tenant_id"], bf["case_id"], bf["comm_id"]
    call_count = {"n": 0}

    def endpoint(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/gmail/v1/users/me/messages":
            call_count["n"] += 1
            return _list_response(["bounce-1"])
        if path == "/gmail/v1/users/me/messages/bounce-1":
            return httpx.Response(
                200, json=_dsn_message(bounce_id="bounce-1", thread_id=ORIGINAL_MESSAGE_ID)
            )
        raise AssertionError(f"unexpected Gmail request: {path}")

    monkeypatch.setattr(
        "app.connectors.gmail_bounce._http_transport", httpx.MockTransport(endpoint)
    )

    with tenant_connection(tenant_id) as conn:
        scan_bounces(conn, _job(tenant_id))
    first_bounced_at = _communication(comm_id)[0]
    first_audit_len = len(_audit_rows(tenant_id))
    assert _case_state(case_id) == "HUMAN_REVIEW"

    # A second, overlapping scan (same candidate message still returned) must not
    # re-flag the contact, re-audit, or attempt an already-invalid ESCALATE transition.
    with tenant_connection(tenant_id) as conn:
        scan_bounces(conn, _job(tenant_id))

    assert call_count["n"] == 2
    assert _communication(comm_id)[0] == first_bounced_at
    assert len(_audit_rows(tenant_id)) == first_audit_len
    assert _case_state(case_id) == "HUMAN_REVIEW"


def test_scan_bounces_is_a_noop_when_gmail_is_not_connected(
    bf: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.gmail_bounce import scan_bounces

    tenant_id = bf["tenant_id"]
    with admin_connection() as conn:
        conn.execute(
            "update integrations set status = 'revoked'"
            " where tenant_id = %s and provider = 'gmail'",
            (tenant_id,),
        )

    def endpoint(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("a disconnected tenant must never call Gmail")

    monkeypatch.setattr(
        "app.connectors.gmail_bounce._http_transport", httpx.MockTransport(endpoint)
    )

    with tenant_connection(tenant_id) as conn:
        scan_bounces(conn, _job(tenant_id))
