"""TDD coverage for document text extraction (#61, part 2 of #33).

Fixtures under tests/fixtures are hand-made (< 2KB each): one per allowed
format, a blank-page PDF standing in for a scanned image, and an EXE header
renamed .pdf. The DB tests mirror test_gmail_replies.py's tenant fixture.
"""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from cryptography.fernet import Fernet

from app.documents import EXTRACTION_EMPTY, DocumentRejected, extract_text, ingest_attachment
from app.migrate import run
from app.queue import Job
from app.tenancy import admin_connection, tenant_connection

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")
FIXTURES = Path(__file__).parent / "fixtures"


def _db_reachable() -> bool:
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=2) as conn:
            conn.execute("select 1")
        return True
    except psycopg.Error:
        return False


needs_db = pytest.mark.skipif(
    not _db_reachable(),
    reason=f"DATABASE_URL ({DATABASE_URL}) is unreachable; start it with scripts/dev-local.sh up",
)


def _fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


# --------------------------------------------------------------- extract_text


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("po.pdf", "PO-1001"),
        ("contract.docx", "Master Services Agreement"),
        ("remittance.xlsx", "INV-9"),
        ("remittance.csv", "INV-9"),
        ("note.txt", "INV-9"),
    ],
)
def test_extract_text_per_format(name: str, expected: str) -> None:
    text = extract_text(name, _fixture(name))
    assert expected in text


def test_extract_text_rejects_exe_renamed_pdf() -> None:
    with pytest.raises(DocumentRejected, match="magic"):
        extract_text("bad-magic.pdf", _fixture("bad-magic.pdf"))


def test_extract_text_rejects_disallowed_extension() -> None:
    with pytest.raises(DocumentRejected, match="type"):
        extract_text("invoice.exe", b"MZ" + b"\x00" * 100)


def test_extract_text_rejects_files_over_10mb() -> None:
    blob = b"%PDF-1.4\n" + b"\x00" * (11 * 1024 * 1024)
    with pytest.raises(DocumentRejected, match="size"):
        extract_text("huge.pdf", blob)


def test_extract_text_scanned_pdf_yields_empty_string() -> None:
    assert extract_text("scanned.pdf", _fixture("scanned.pdf")) == ""


# --------------------------------------------------------------- DB ingestion

ORIGINAL_MESSAGE_ID = "gmail-msg-abc"
REPLY_MESSAGE_ID = "reply-att"
ATTACHMENT_ID = "att-1"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


@pytest.fixture
def tenant(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    run(DATABASE_URL)
    tenant_id, customer_id, invoice_id, case_id = uuid4(), uuid4(), uuid4(), uuid4()

    encryption_key = Fernet.generate_key()
    monkeypatch.setenv("APP_ENCRYPTION_KEY", encryption_key.decode())
    token_blob = Fernet(encryption_key).encrypt(
        json.dumps(
            {
                "access_token": "sandbox-gmail-access-token",
                "refresh_token": "sandbox-gmail-refresh-token",
                "token_type": "Bearer",
                "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
                "scope": "https://www.googleapis.com/auth/gmail.readonly",
            }
        ).encode()
    )

    with admin_connection() as conn:
        conn.execute("insert into tenants (id, name) values (%s, 'Docs Test Tenant')", (tenant_id,))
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
                                  balance_cents, issued_date, due_date, po_reference, status,
                                  synced_at)
            values (%s, %s, %s, 'i-1', 'INV-9', 50000, 50000, %s, %s, 'PO-1001', 'Open', now())
            """,
            (invoice_id, tenant_id, customer_id, date(2026, 6, 1), date(2026, 7, 1)),
        )
        conn.execute(
            "insert into collection_cases (id, tenant_id, invoice_id, blocker_type,"
            " blocker_confidence) values (%s, %s, %s, 'missing_po', 0.8)",
            (case_id, tenant_id, invoice_id),
        )
        conn.execute(
            "insert into communications (tenant_id, case_id, direction, draft_body, sent_body,"
            " gmail_message_id) values (%s, %s, 'outbound', 'hi', 'hi', %s)",
            (tenant_id, case_id, ORIGINAL_MESSAGE_ID),
        )

    yield {
        "tenant_id": tenant_id,
        "customer_id": customer_id,
        "invoice_id": invoice_id,
        "case_id": case_id,
    }

    with admin_connection() as conn:
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        for table in (
            "jobs",
            "purchase_orders",
            "contracts",
            "documents",
            "communications",
            "collection_cases",
            "invoices",
            "customers",
            "integrations",
        ):
            conn.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


def _documents(tenant_id: UUID) -> list[tuple[Any, ...]]:
    with admin_connection() as conn:
        return conn.execute(
            "select id, filename, doc_type, content from documents where tenant_id = %s"
            " order by created_at",
            (tenant_id,),
        ).fetchall()


def _audit_actions(tenant_id: UUID) -> list[tuple[Any, ...]]:
    with admin_connection() as conn:
        return conn.execute(
            "select action, entity_type, entity_id, after from audit_log where tenant_id = %s",
            (tenant_id,),
        ).fetchall()


def _ingest(t: dict[str, Any], name: str) -> UUID | None:
    with tenant_connection(t["tenant_id"]) as conn:
        return ingest_attachment(
            conn, t["tenant_id"], t["customer_id"], t["case_id"], name, _fixture(name)
        )


@needs_db
def test_rejected_file_creates_no_row_and_audits_the_case(tenant: dict[str, Any]) -> None:
    assert _ingest(tenant, "bad-magic.pdf") is None

    assert _documents(tenant["tenant_id"]) == []
    ((action, entity_type, entity_id, after),) = _audit_actions(tenant["tenant_id"])
    assert action == "document_rejected"
    assert (entity_type, entity_id) == ("collection_case", tenant["case_id"])
    assert after["filename"] == "bad-magic.pdf"
    assert "magic" in after["reason"]


@needs_db
def test_scanned_pdf_is_stored_with_empty_marker(tenant: dict[str, Any]) -> None:
    doc_id = _ingest(tenant, "scanned.pdf")

    ((stored_id, filename, doc_type, content),) = _documents(tenant["tenant_id"])
    assert stored_id == doc_id
    assert (filename, doc_type, content) == ("scanned.pdf", "other", EXTRACTION_EMPTY)


@needs_db
def test_po_document_creates_purchase_order_linked_to_invoice(tenant: dict[str, Any]) -> None:
    doc_id = _ingest(tenant, "po.pdf")

    ((_, _, doc_type, content),) = _documents(tenant["tenant_id"])
    assert doc_type == "po"
    assert "PO-1001" in content
    with admin_connection() as conn:
        rows = conn.execute(
            "select customer_id, document_id, po_number, amount_cents, invoice_id"
            " from purchase_orders where tenant_id = %s",
            (tenant["tenant_id"],),
        ).fetchall()
    assert rows == [(tenant["customer_id"], doc_id, "PO-1001", None, tenant["invoice_id"])]


@needs_db
def test_contract_document_creates_contract_row(tenant: dict[str, Any]) -> None:
    doc_id = _ingest(tenant, "contract.docx")

    ((_, _, doc_type, _),) = _documents(tenant["tenant_id"])
    assert doc_type == "contract"
    with admin_connection() as conn:
        rows = conn.execute(
            "select customer_id, document_id, title, payment_terms, effective_date, end_date"
            " from contracts where tenant_id = %s",
            (tenant["tenant_id"],),
        ).fetchall()
    assert rows == [(tenant["customer_id"], doc_id, None, None, None, None)]


# --------------------------------------------------------------- Gmail hook + backfill


def _gmail_transport(attachment: bytes) -> httpx.MockTransport:
    """Serve the owned thread, the reply message, and the reply's attachment bytes."""

    reply = {
        "id": REPLY_MESSAGE_ID,
        "threadId": ORIGINAL_MESSAGE_ID,
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [{"name": "From", "value": "ap@acme-co.example"}],
            "parts": [
                {"mimeType": "text/plain", "body": {"data": _b64(b"See attached PO.")}},
                {
                    "mimeType": "application/pdf",
                    "filename": "po.pdf",
                    "body": {"attachmentId": ATTACHMENT_ID, "size": len(attachment)},
                },
            ],
        },
    }
    root = {
        "id": ORIGINAL_MESSAGE_ID,
        "threadId": ORIGINAL_MESSAGE_ID,
        "payload": {"mimeType": "text/plain", "headers": [], "body": {"data": _b64(b"hi")}},
    }

    def endpoint(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith(f"/threads/{ORIGINAL_MESSAGE_ID}"):
            return httpx.Response(200, json={"messages": [root, reply]})
        if path.endswith(f"/messages/{REPLY_MESSAGE_ID}"):
            return httpx.Response(200, json=reply)
        if path.endswith(f"/messages/{REPLY_MESSAGE_ID}/attachments/{ATTACHMENT_ID}"):
            return httpx.Response(200, json={"size": len(attachment), "data": _b64(attachment)})
        return httpx.Response(404, json={"error": {"message": f"unexpected {path}"}})

    return httpx.MockTransport(endpoint)


@needs_db
def test_gmail_poll_extracts_attachment_text(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.connectors.gmail_replies import gmail_poll

    tenant_id = tenant["tenant_id"]
    monkeypatch.setattr(
        "app.connectors.gmail_replies._http_transport", _gmail_transport(_fixture("po.pdf"))
    )

    with tenant_connection(tenant_id) as conn:
        gmail_poll(
            conn,
            Job(
                id=uuid4(),
                tenant_id=tenant_id,
                kind="gmail_poll",
                payload={},
                run_at=datetime.now(UTC),
                claimed_at=datetime.now(UTC),
                finished_at=None,
                attempts=1,
                last_error=None,
                status="running",
            ),
        )

    ((_, filename, doc_type, content),) = _documents(tenant_id)
    assert (filename, doc_type) == ("po.pdf", "po")
    assert "PO-1001" in content


@needs_db
def test_backfill_converts_placeholder_rows_idempotently(
    tenant: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.backfill_documents import backfill
    from app.connectors.gmail_replies import ATTACHMENT_PLACEHOLDER

    tenant_id, case_id = tenant["tenant_id"], tenant["case_id"]
    with admin_connection() as conn:
        conn.execute(
            "insert into communications (tenant_id, case_id, direction, sent_body,"
            " gmail_message_id) values (%s, %s, 'inbound', 'See attached PO.', %s)",
            (tenant_id, case_id, REPLY_MESSAGE_ID),
        )
        conn.execute(
            "insert into documents (tenant_id, customer_id, case_id, source, filename, content)"
            " values (%s, %s, %s, 'email_attachment', 'po.pdf', %s)",
            (tenant_id, tenant["customer_id"], case_id, ATTACHMENT_PLACEHOLDER),
        )
    monkeypatch.setattr(
        "app.connectors.gmail_replies._http_transport", _gmail_transport(_fixture("po.pdf"))
    )

    assert backfill(tenant_id) == 1
    assert backfill(tenant_id) == 0

    ((_, filename, doc_type, content),) = _documents(tenant_id)
    assert (filename, doc_type) == ("po.pdf", "po")
    assert "PO-1001" in content
    with admin_connection() as conn:
        (count,) = conn.execute(
            "select count(*) from purchase_orders where tenant_id = %s", (tenant_id,)
        ).fetchone()
    assert count == 1
