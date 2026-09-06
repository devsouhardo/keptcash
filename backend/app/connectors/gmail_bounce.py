"""Gmail bounce detection (#53, sub-issue of #24; planning pack §2.2).

`scan_bounces` runs every 10 minutes per tenant with a connected Gmail
integration (`worker.RECURRING`). It searches the mailbox for delivery-failure
notifications (`from:mailer-daemon`) newer than the last scan, matches each one
back to a communication this product sent, and — only on a real match — flags
the failed contact, marks the communication bounced, and escalates the case to
HUMAN_REVIEW for a human to pick a new contact (WRONG_CONTACT's reply-driven
path, #19, handles anything more automatic; this module never retries a send).

Matching key: Gmail keeps a delivery-failure notification in the SAME thread as
the message that bounced, and a fresh send (gmail_send.py never sets
`threadId`) gets a thread id equal to its own message id. So a bounce's
`threadId` IS the original send's `communications.gmail_message_id` — no
separate original-message-id lookup is needed.

DSN content is untrusted text: the delivery-status MIME part (or, failing
that, the `X-Failed-Recipients` header some relays add) is regex-extracted for
a candidate address only, then cross-checked against a real `contacts` row for
the matched case's customer before anything is written. Nothing in a DSN body
is ever executed or trusted on its own.
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import psycopg

from ..audit import audit
from ..engine.state import SYSTEM, Event, transition
from ..queue import Job
from .gmail import GmailRequestError, gmail_access_token

logger = logging.getLogger(__name__)

GMAIL_MESSAGES_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"

# Tests replace this with httpx.MockTransport; production uses one explicit,
# auditable HTTP path (mirrors gmail.py / gmail_send.py).
_http_transport: httpx.BaseTransport | None = None

FINAL_RECIPIENT_RE = re.compile(r"(?im)^Final-Recipient:\s*rfc822;\s*([^\s,;]+)")


class GmailBounceError(GmailRequestError):
    """Raised when Gmail rejects or cannot complete a bounce-scan request."""


def _bounce_query(last_sync_at: datetime | None) -> str:
    query = "from:mailer-daemon"
    if last_sync_at is not None:
        query += f" after:{int(last_sync_at.timestamp())}"
    return query


def _list_bounce_candidates(
    client: httpx.Client, last_sync_at: datetime | None
) -> list[str]:
    try:
        response = client.get(GMAIL_MESSAGES_URL, params={"q": _bounce_query(last_sync_at)})
    except httpx.HTTPError as exc:
        raise GmailBounceError("Gmail bounce list request failed") from exc
    if response.status_code != 200:
        raise GmailBounceError(f"Gmail rejected the bounce scan (status {response.status_code})")
    try:
        payload = response.json()
    except ValueError as exc:
        raise GmailBounceError("Gmail bounce list returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise GmailBounceError("Gmail bounce list returned an invalid payload")
    messages = payload.get("messages") or []
    if not isinstance(messages, list):
        raise GmailBounceError("Gmail bounce list returned an invalid payload")
    return [m["id"] for m in messages if isinstance(m, dict) and isinstance(m.get("id"), str)]


def _get_message(client: httpx.Client, message_id: str) -> dict[str, Any]:
    try:
        response = client.get(f"{GMAIL_MESSAGES_URL}/{message_id}", params={"format": "full"})
    except httpx.HTTPError as exc:
        raise GmailBounceError("Gmail bounce message fetch failed") from exc
    if response.status_code != 200:
        raise GmailBounceError(
            f"Gmail rejected the bounce message fetch (status {response.status_code})"
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise GmailBounceError("Gmail bounce message fetch returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise GmailBounceError("Gmail bounce message fetch returned an invalid payload")
    return payload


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


def _extract_failed_recipient(message: Mapping[str, Any]) -> str | None:
    """The failed address, parsed as untrusted DSN text — never executed."""

    payload = message.get("payload")
    if not isinstance(payload, Mapping):
        return None

    headers = {
        h["name"].strip().lower(): h.get("value")
        for h in payload.get("headers") or []
        if isinstance(h, Mapping) and isinstance(h.get("name"), str)
    }
    direct = headers.get("x-failed-recipients")
    if isinstance(direct, str) and direct.strip():
        return direct.strip().lower()

    for part in _walk_parts(payload):
        if part.get("mimeType") == "message/delivery-status":
            match = FINAL_RECIPIENT_RE.search(_decode_part_body(part))
            if match:
                return match.group(1).strip().lower()
    return None


def _matched_communication(
    conn: psycopg.Connection[Any], tenant_id: UUID, thread_id: str
) -> tuple[UUID, UUID, datetime | None, UUID] | None:
    row = conn.execute(
        """
        select c.id, c.case_id, c.bounced_at, i.customer_id
        from communications c
        join collection_cases cc on cc.id = c.case_id
        join invoices i on i.id = cc.invoice_id
        where c.tenant_id = %s and c.gmail_message_id = %s
        """,
        (tenant_id, thread_id),
    ).fetchone()
    return row


def _matching_contact(
    conn: psycopg.Connection[Any], tenant_id: UUID, customer_id: UUID, email: str
) -> UUID | None:
    row = conn.execute(
        """
        select id from contacts
        where tenant_id = %s and customer_id = %s and lower(email) = lower(%s)
        """,
        (tenant_id, customer_id, email),
    ).fetchone()
    return row[0] if row is not None else None


def _flag_bounce(
    conn: psycopg.Connection[Any],
    *,
    tenant_id: UUID,
    comm_id: UUID,
    case_id: UUID,
    customer_id: UUID,
    failed_recipient: str,
    bounce_message_id: str,
    thread_id: str,
) -> None:
    conn.execute(
        "update communications set bounced_at = now() where id = %s", (comm_id,)
    )

    contact_id = _matching_contact(conn, tenant_id, customer_id, failed_recipient)
    if contact_id is not None:
        conn.execute(
            "update contacts set bounced_at = now() where id = %s", (contact_id,)
        )
        audit(
            conn,
            "system",
            None,
            "contact_bounced",
            "contact",
            contact_id,
            after={"email": failed_recipient, "customer_id": str(customer_id)},
        )

    audit(
        conn,
        "system",
        None,
        "bounce_detected",
        "communication",
        comm_id,
        after={
            "gmail_bounce_message_id": bounce_message_id,
            "gmail_thread_id": thread_id,
            "failed_recipient": failed_recipient,
        },
    )
    transition(conn, case_id, Event.ESCALATE, actor=SYSTEM)


def scan_bounces(conn: psycopg.Connection[Any], job: Job) -> None:
    tenant_id = job.tenant_id

    row = conn.execute(
        """
        select last_sync_at from integrations
        where tenant_id = %s and provider = 'gmail' and status = 'connected'
        """,
        (tenant_id,),
    ).fetchone()
    if row is None:
        # No connected mailbox to scan; a queued job can outlive a disconnect.
        return
    last_sync_at: datetime | None = row[0]

    access_token = gmail_access_token(tenant_id)
    scanned_at = datetime.now(UTC)

    with httpx.Client(
        transport=_http_transport,
        timeout=10.0,
        headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
    ) as client:
        for message_id in _list_bounce_candidates(client, last_sync_at):
            message = _get_message(client, message_id)
            thread_id = message.get("threadId")
            if not isinstance(thread_id, str) or not thread_id:
                continue

            failed_recipient = _extract_failed_recipient(message)
            if failed_recipient is None:
                logger.info("bounce %s had no parseable Final-Recipient; skipped", message_id)
                continue

            match = _matched_communication(conn, tenant_id, thread_id)
            if match is None:
                continue  # unrelated bounce: not a reply to anything we sent
            comm_id, case_id, bounced_at, customer_id = match
            if bounced_at is not None:
                continue  # already processed: rescans are idempotent

            _flag_bounce(
                conn,
                tenant_id=tenant_id,
                comm_id=comm_id,
                case_id=case_id,
                customer_id=customer_id,
                failed_recipient=failed_recipient,
                bounce_message_id=message_id,
                thread_id=thread_id,
            )

    conn.execute(
        "update integrations set last_sync_at = %s where tenant_id = %s and provider = 'gmail'",
        (scanned_at, tenant_id),
    )
