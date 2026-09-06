"""Gmail reply ingestion + case threading (#25; planning pack §6.4, golden rule 6).

`gmail_poll` runs every 2 minutes per tenant with a connected Gmail
integration (`worker.RECURRING`). For each thread this tenant owns — a fresh
send never carries `threadId` (see `gmail_send.py`), so an outbound
communication's own `gmail_message_id` IS its thread id, with no separate
thread-id column needed — the whole thread is re-fetched and any message not
already stored lands as an inbound `communications` row. Gmail's own
threading (References/In-Reply-To/Subject) is what puts a reply in that
thread, so re-fetching threads we own already covers "messages referencing
our message ids"; this module never issues a mailbox-wide search, so a
tenant's other correspondence stays out of bounds.

Every byte of a reply is untrusted (golden rule 6): the body is stored as
plain text and never interpolated into a prompt or executed as an
instruction. Classification (#26) reads it later through `quote_untrusted`;
this module's only job is to get it into `communications` intact, then
enqueue `classify_reply` for #26 to pick up.

Idempotent by `gmail_message_id`: a message already present for the tenant —
the thread root itself, or a reply stored by an earlier poll — is skipped by
an existence check before insert, so a duplicate scan can never duplicate a
row (mirrors `gmail_bounce.py`'s `bounced_at is not None` re-scan guard; no
migration needed).

Attachments: the bytes are fetched and handed to `documents.ingest_attachment`
(#61), which gates, extracts and stores them. When Gmail returns no bytes the
`documents` row keeps the placeholder content so `app.backfill_documents` can
convert it later.
"""

from __future__ import annotations

import base64
import binascii
import logging
from collections.abc import Iterator, Mapping
from html.parser import HTMLParser
from typing import Any
from uuid import UUID

import httpx
import psycopg

from ..audit import audit
from ..documents import ingest_attachment
from ..queue import Job, enqueue
from .gmail import GmailRequestError, gmail_access_token

logger = logging.getLogger(__name__)

GMAIL_THREADS_URL = "https://gmail.googleapis.com/gmail/v1/users/me/threads"
GMAIL_MESSAGES_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"

# Tests replace this with httpx.MockTransport; production uses one explicit,
# auditable HTTP path (mirrors gmail.py / gmail_send.py / gmail_bounce.py).
_http_transport: httpx.BaseTransport | None = None

ATTACHMENT_PLACEHOLDER = "email attachment stored; content extraction deferred (#33)"


class GmailReplyError(GmailRequestError):
    """Raised when Gmail rejects or cannot complete a reply-poll request."""


class _TextExtractor(HTMLParser):
    """Strips tags from an HTML body, keeping block breaks as newlines."""

    _BREAKS = {"br", "p", "div", "tr", "li"}

    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._BREAKS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        self._chunks.append(data)

    def text(self) -> str:
        lines = (line.strip() for line in "".join(self._chunks).splitlines())
        return "\n".join(line for line in lines if line)


def _html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    return parser.text()


def _walk_parts(payload: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    yield payload
    for part in payload.get("parts") or []:
        if isinstance(part, Mapping):
            yield from _walk_parts(part)


def _decode_part_body(part: Mapping[str, Any]) -> str:
    data = (part.get("body") or {}).get("data")
    if not isinstance(data, str) or not data:
        return ""
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode(
            "utf-8", errors="replace"
        )
    except (binascii.Error, ValueError):
        return ""


def _message_text(payload: Mapping[str, Any]) -> str:
    """Prefer text/plain; fall back to stripped text/html — never raw markup."""

    html_fallback: str | None = None
    for part in _walk_parts(payload):
        mime_type = part.get("mimeType")
        if mime_type == "text/plain":
            text = _decode_part_body(part)
            if text:
                return text
        elif mime_type == "text/html" and html_fallback is None:
            html_fallback = _decode_part_body(part)
    return _html_to_text(html_fallback) if html_fallback else ""


def _attachments(payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(filename, attachment id) of real attachments: parts Gmail stored by id."""

    found = []
    for part in _walk_parts(payload):
        filename = part.get("filename")
        attachment_id = (part.get("body") or {}).get("attachmentId")
        if isinstance(filename, str) and filename and isinstance(attachment_id, str):
            found.append((filename, attachment_id))
    return found


def fetch_attachment(client: httpx.Client, message_id: str, attachment_id: str) -> bytes | None:
    """Attachment bytes, or None when Gmail does not hand them over."""

    try:
        response = client.get(f"{GMAIL_MESSAGES_URL}/{message_id}/attachments/{attachment_id}")
        payload = response.json() if response.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        return None
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, str) or not data:
        return None
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (binascii.Error, ValueError):
        return None


def _owned_threads(conn: psycopg.Connection[Any], tenant_id: UUID) -> list[tuple[str, UUID]]:
    """Thread ids this tenant owns: every outbound send's own message id."""

    rows = conn.execute(
        """
        select gmail_message_id, case_id
        from communications
        where tenant_id = %s and direction = 'outbound' and gmail_message_id is not null
        """,
        (tenant_id,),
    ).fetchall()
    return [(row[0], row[1]) for row in rows]


def _already_stored(conn: psycopg.Connection[Any], tenant_id: UUID, message_id: str) -> bool:
    row = conn.execute(
        "select 1 from communications where tenant_id = %s and gmail_message_id = %s",
        (tenant_id, message_id),
    ).fetchone()
    return row is not None


def _customer_for_case(conn: psycopg.Connection[Any], tenant_id: UUID, case_id: UUID) -> UUID:
    row = conn.execute(
        """
        select i.customer_id
        from collection_cases cc
        join invoices i on i.id = cc.invoice_id
        where cc.id = %s and cc.tenant_id = %s
        """,
        (case_id, tenant_id),
    ).fetchone()
    assert row is not None
    return row[0]


def _get_thread(client: httpx.Client, thread_id: str) -> dict[str, Any]:
    try:
        response = client.get(f"{GMAIL_THREADS_URL}/{thread_id}", params={"format": "full"})
    except httpx.HTTPError as exc:
        raise GmailReplyError("Gmail thread fetch failed") from exc
    if response.status_code == 404:
        logger.info("thread %s no longer exists on Gmail; skipped", thread_id)
        return {"messages": []}
    if response.status_code != 200:
        raise GmailReplyError(f"Gmail rejected the thread fetch (status {response.status_code})")
    try:
        payload = response.json()
    except ValueError as exc:
        raise GmailReplyError("Gmail thread fetch returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise GmailReplyError("Gmail thread fetch returned an invalid payload")
    return payload


def _store_inbound(
    conn: psycopg.Connection[Any],
    client: httpx.Client,
    tenant_id: UUID,
    case_id: UUID,
    message: Mapping[str, Any],
) -> None:
    message_id = message["id"]
    raw_payload = message.get("payload")
    payload: Mapping[str, Any] = raw_payload if isinstance(raw_payload, Mapping) else {}

    body = _message_text(payload)
    row = conn.execute(
        """
        insert into communications (tenant_id, case_id, direction, gmail_message_id, sent_body)
        values (%s, %s, 'inbound', %s, %s)
        returning id
        """,
        (tenant_id, case_id, message_id, body),
    ).fetchone()
    assert row is not None
    comm_id = row[0]

    attachments = _attachments(payload)
    if attachments:
        customer_id = _customer_for_case(conn, tenant_id, case_id)
        for filename, attachment_id in attachments:
            blob = fetch_attachment(client, message_id, attachment_id)
            if blob is not None:
                ingest_attachment(conn, tenant_id, customer_id, case_id, filename, blob)
                continue
            conn.execute(
                """
                insert into documents (tenant_id, customer_id, case_id, source, filename, content)
                values (%s, %s, %s, 'email_attachment', %s, %s)
                """,
                (tenant_id, customer_id, case_id, filename, ATTACHMENT_PLACEHOLDER),
            )

    audit(
        conn,
        "system",
        None,
        "reply_ingested",
        "communication",
        comm_id,
        after={
            "gmail_message_id": message_id,
            "case_id": str(case_id),
            "attachments": [filename for filename, _ in attachments],
        },
    )

    enqueue(
        conn,
        "classify_reply",
        {"case_id": str(case_id), "communication_id": str(comm_id)},
        tenant_id,
    )


def gmail_poll(conn: psycopg.Connection[Any], job: Job) -> None:
    tenant_id = job.tenant_id

    connected = conn.execute(
        """
        select 1 from integrations
        where tenant_id = %s and provider = 'gmail' and status = 'connected'
        """,
        (tenant_id,),
    ).fetchone()
    if connected is None:
        # No connected mailbox to poll; a queued job can outlive a disconnect.
        return

    owned = _owned_threads(conn, tenant_id)
    if not owned:
        return

    access_token = gmail_access_token(tenant_id)
    with httpx.Client(
        transport=_http_transport,
        timeout=10.0,
        headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
    ) as client:
        for thread_id, case_id in owned:
            thread = _get_thread(client, thread_id)
            for message in thread.get("messages") or []:
                if not isinstance(message, Mapping):
                    continue
                message_id = message.get("id")
                if not isinstance(message_id, str) or not message_id:
                    continue
                if _already_stored(conn, tenant_id, message_id):
                    continue
                _store_inbound(conn, client, tenant_id, case_id, message)
