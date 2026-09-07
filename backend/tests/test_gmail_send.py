"""TDD coverage for the Gmail send handler (#52): MockTransport only, no live mailbox.

Mirrors test_qbo_sync.py's fixture shape (tenant + customer + invoice seeded
via admin_connection, transport swapped with httpx.MockTransport) and reuses
test_approval.py's "Subject: ...\\n\\n<body>" communication-row convention.
"""

from __future__ import annotations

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


@pytest.fixture
def gs(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    run(DATABASE_URL)
    tenant_id = uuid4()
    customer_id = uuid4()
    invoice_id = uuid4()
    case_id = uuid4()
    comm_id = uuid4()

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
                "scope": "https://www.googleapis.com/auth/gmail.send",
            }
        ).encode()
    )

    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, name) values (%s, %s)",
            (tenant_id, "Gmail Send Test Tenant"),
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
            "insert into collection_cases (id, tenant_id, invoice_id, blocker_type,"
            " blocker_confidence) values (%s, %s, %s, 'forgetfulness', 0.8)",
            (case_id, tenant_id, invoice_id),
        )
        conn.execute(
            "insert into communications (id, tenant_id, case_id, direction, draft_body,"
            " sent_body) values (%s, %s, %s, 'outbound', %s, %s)",
            (comm_id, tenant_id, case_id, DRAFT, DRAFT),
        )

    yield {
        "tenant_id": tenant_id,
        "customer_id": customer_id,
        "case_id": case_id,
        "comm_id": comm_id,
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


def _add_contact(
    tenant_id: UUID, customer_id: UUID, email: str, *, is_billing: bool = True
) -> None:
    with admin_connection() as conn:
        conn.execute(
            "insert into contacts (tenant_id, customer_id, email, is_billing)"
            " values (%s, %s, %s, %s)",
            (tenant_id, customer_id, email, is_billing),
        )


def _job(tenant_id: UUID, case_id: UUID, comm_id: UUID, attempts: int = 1) -> Job:
    return Job(
        id=uuid4(),
        tenant_id=tenant_id,
        kind="send_email",
        payload={"case_id": str(case_id), "communication_id": str(comm_id)},
        run_at=datetime.now(UTC),
        claimed_at=datetime.now(UTC),
        finished_at=None,
        attempts=attempts,
        last_error=None,
        status="running",
    )


def _enqueue_job(tenant_id: UUID, case_id: UUID, comm_id: UUID, attempts: int = 1) -> Job:
    """Insert the job row (throttle tests read it back) and return the Job value."""
    job = _job(tenant_id, case_id, comm_id, attempts=attempts)
    with admin_connection() as conn:
        conn.execute(
            """
            insert into jobs (id, tenant_id, kind, payload, run_at, claimed_at, attempts, status)
            values (%s, %s, %s, %s::jsonb, %s, %s, %s, 'running')
            """,
            (
                job.id,
                tenant_id,
                "send_email",
                json.dumps(job.payload),
                job.run_at,
                job.claimed_at,
                attempts,
            ),
        )
    return job


def _communication(comm_id: UUID) -> tuple[Any, ...]:
    with admin_connection() as conn:
        row = conn.execute(
            "select gmail_message_id, sent_body from communications where id = %s",
            (comm_id,),
        ).fetchone()
    assert row is not None
    return row


def _audit_rows(tenant_id: UUID) -> list[tuple[str, dict[str, Any] | None]]:
    with admin_connection() as conn:
        return conn.execute(
            "select action, after from audit_log where tenant_id = %s order by id",
            (tenant_id,),
        ).fetchall()


def _job_row(job_id: UUID) -> tuple[Any, ...]:
    with admin_connection() as conn:
        row = conn.execute(
            "select status, attempts, run_at from jobs where id = %s", (job_id,)
        ).fetchone()
    assert row is not None
    return row


def _send_response(message_id: str = "gmail-msg-1", thread_id: str | None = None) -> httpx.Response:
    return httpx.Response(
        200, json={"id": message_id, "threadId": thread_id or message_id}
    )


def test_send_email_is_registered_with_the_worker() -> None:
    from app.connectors.gmail_send import send_email
    from app.worker import HANDLERS

    assert HANDLERS["send_email"] is send_email


def test_send_email_headers_are_correct_and_id_stored_only_after_200(
    gs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.gmail_send import send_email

    tenant_id, customer_id, case_id, comm_id = (
        gs["tenant_id"],
        gs["customer_id"],
        gs["case_id"],
        gs["comm_id"],
    )
    _add_contact(tenant_id, customer_id, "billing@acme-co.example")

    captured: dict[str, Any] = {}

    def endpoint(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["content_type"] = request.headers.get("Content-Type")
        captured["body"] = json.loads(request.content)
        return _send_response("gmail-msg-abc")

    monkeypatch.setattr("app.connectors.gmail_send._http_transport", httpx.MockTransport(endpoint))

    with tenant_connection(tenant_id) as conn:
        send_email(conn, _job(tenant_id, case_id, comm_id))

    assert captured["auth"] == "Bearer sandbox-gmail-access-token"
    assert captured["content_type"] == "application/json"
    assert "threadId" not in captured["body"], "a first send must thread fresh, never reuse one"
    raw = captured["body"]["raw"]
    import base64

    decoded = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode()
    assert "To: billing@acme-co.example" in decoded
    assert "Subject: Invoice INV-9 is overdue" in decoded
    assert "Invoice INV-9 is overdue." in decoded

    message_id, sent_body = _communication(comm_id)
    assert message_id == "gmail-msg-abc"
    assert sent_body == DRAFT

    actions = _audit_rows(tenant_id)
    assert actions[-1][0] == "email_sent"
    assert actions[-1][1] == {
        "gmail_message_id": "gmail-msg-abc",
        "gmail_thread_id": "gmail-msg-abc",
        "mail_provider": "gmail",
        "domain": "acme-co.example",
    }


def test_send_email_does_not_store_an_id_when_gmail_rejects_the_send(
    gs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.gmail_send import GmailSendError, send_email

    tenant_id, customer_id, case_id, comm_id = (
        gs["tenant_id"],
        gs["customer_id"],
        gs["case_id"],
        gs["comm_id"],
    )
    _add_contact(tenant_id, customer_id, "billing@acme-co.example")
    monkeypatch.setattr(
        "app.connectors.gmail_send._http_transport",
        httpx.MockTransport(lambda _r: httpx.Response(500)),
    )

    with tenant_connection(tenant_id) as conn, pytest.raises(GmailSendError):
        send_email(conn, _job(tenant_id, case_id, comm_id))

    message_id, _ = _communication(comm_id)
    assert message_id is None
    assert _audit_rows(tenant_id) == []


def test_send_email_refuses_a_customer_with_no_billing_contact(
    gs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.gmail_send import NonContactRecipientError, send_email

    tenant_id, case_id, comm_id = gs["tenant_id"], gs["case_id"], gs["comm_id"]

    def endpoint(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("Gmail must never be called for a non-contact recipient")

    monkeypatch.setattr("app.connectors.gmail_send._http_transport", httpx.MockTransport(endpoint))

    with tenant_connection(tenant_id) as conn, pytest.raises(NonContactRecipientError):
        send_email(conn, _job(tenant_id, case_id, comm_id))

    message_id, _ = _communication(comm_id)
    assert message_id is None


def test_send_email_refuses_a_contact_that_is_not_flagged_billing(
    gs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.gmail_send import NonContactRecipientError, send_email

    tenant_id, customer_id, case_id, comm_id = (
        gs["tenant_id"],
        gs["customer_id"],
        gs["case_id"],
        gs["comm_id"],
    )
    _add_contact(tenant_id, customer_id, "someone-else@acme-co.example", is_billing=False)

    def endpoint(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("Gmail must never be called for a non-billing contact")

    monkeypatch.setattr("app.connectors.gmail_send._http_transport", httpx.MockTransport(endpoint))

    with tenant_connection(tenant_id) as conn, pytest.raises(NonContactRecipientError):
        send_email(conn, _job(tenant_id, case_id, comm_id))


def test_send_email_throttle_defers_the_job_without_burning_a_failure_attempt(
    gs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.gmail_send import DEFAULT_MAX_SENDS_PER_DOMAIN_HOUR, send_email

    tenant_id, customer_id, case_id, comm_id = (
        gs["tenant_id"],
        gs["customer_id"],
        gs["case_id"],
        gs["comm_id"],
    )
    _add_contact(tenant_id, customer_id, "billing@acme-co.example")

    with tenant_connection(tenant_id) as conn:
        for _ in range(DEFAULT_MAX_SENDS_PER_DOMAIN_HOUR):
            conn.execute(
                """
                insert into audit_log (tenant_id, actor_type, action, entity_type, entity_id, after)
                values (current_setting('app.tenant_id')::uuid, 'system', 'email_sent',
                        'communication', %s, %s::jsonb)
                """,
                (uuid4(), json.dumps({"domain": "acme-co.example"})),
            )
    seeded_audit_rows = len(_audit_rows(tenant_id))

    def endpoint(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("a throttled send must never call Gmail")

    monkeypatch.setattr("app.connectors.gmail_send._http_transport", httpx.MockTransport(endpoint))

    job = _enqueue_job(tenant_id, case_id, comm_id, attempts=1)
    with tenant_connection(tenant_id) as conn:
        send_email(conn, job)

    status, attempts, run_at = _job_row(job.id)
    assert status == "queued"
    assert attempts == 0, "a throttle defer must not count toward the retry limit"
    assert run_at > datetime.now(UTC)

    message_id, _ = _communication(comm_id)
    assert message_id is None
    assert len(_audit_rows(tenant_id)) == seeded_audit_rows, "no email_sent row for a deferred send"


def test_send_email_respects_a_tenant_specific_domain_limit(
    gs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.gmail_send import send_email

    tenant_id, customer_id, case_id, comm_id = (
        gs["tenant_id"],
        gs["customer_id"],
        gs["case_id"],
        gs["comm_id"],
    )
    _add_contact(tenant_id, customer_id, "billing@acme-co.example")
    with admin_connection() as conn:
        conn.execute(
            "update tenants set settings = %s::jsonb where id = %s",
            (json.dumps({"max_sends_per_domain_hour": 1}), tenant_id),
        )
        conn.execute(
            """
            insert into audit_log (tenant_id, actor_type, action, entity_type, entity_id, after)
            values (%s, 'system', 'email_sent', 'communication', %s, %s::jsonb)
            """,
            (tenant_id, uuid4(), json.dumps({"domain": "acme-co.example"})),
        )

    def endpoint(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("the tenant's limit of 1/hour was already met")

    monkeypatch.setattr("app.connectors.gmail_send._http_transport", httpx.MockTransport(endpoint))

    job = _enqueue_job(tenant_id, case_id, comm_id, attempts=1)
    with tenant_connection(tenant_id) as conn:
        send_email(conn, job)

    status, attempts, _ = _job_row(job.id)
    assert status == "queued"
    assert attempts == 0


def test_send_email_is_idempotent_once_a_message_id_is_stored(
    gs: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.gmail_send import send_email

    tenant_id, customer_id, case_id, comm_id = (
        gs["tenant_id"],
        gs["customer_id"],
        gs["case_id"],
        gs["comm_id"],
    )
    _add_contact(tenant_id, customer_id, "billing@acme-co.example")
    with admin_connection() as conn:
        conn.execute(
            "update communications set gmail_message_id = 'already-sent' where id = %s",
            (comm_id,),
        )

    def endpoint(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("an already-sent communication must never be resent")

    monkeypatch.setattr("app.connectors.gmail_send._http_transport", httpx.MockTransport(endpoint))

    with tenant_connection(tenant_id) as conn:
        send_email(conn, _job(tenant_id, case_id, comm_id))

    message_id, _ = _communication(comm_id)
    assert message_id == "already-sent"
    assert _audit_rows(tenant_id) == []
