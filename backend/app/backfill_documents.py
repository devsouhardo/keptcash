"""Convert placeholder attachment rows into extracted text (#61).

    uv run python -m app.backfill_documents

Before #61, `gmail_replies` stored every attachment as a `documents` row with
`ATTACHMENT_PLACEHOLDER` content; it still does when Gmail hands over no bytes.
For each such row this re-reads the case's inbound Gmail messages, finds the
part with the same filename, downloads it and runs `ingest_attachment` on the
existing row. Idempotent: a converted row no longer carries the placeholder, so
a second run finds nothing. One scoped transaction per tenant; tenants without
a connected mailbox or a matching part are logged and left untouched.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any
from uuid import UUID

import httpx
import psycopg

from .connectors import gmail_replies
from .connectors.gmail import GmailRequestError, gmail_access_token
from .connectors.gmail_replies import (
    ATTACHMENT_PLACEHOLDER,
    GMAIL_MESSAGES_URL,
    _attachments,
    fetch_attachment,
)
from .documents import ingest_attachment
from .tenancy import tenant_connection
from .worker import tenant_ids

logger = logging.getLogger(__name__)


def _find_blob(
    client: httpx.Client,
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    case_id: UUID,
    filename: str,
) -> bytes | None:
    """Bytes of the first inbound message part on ``case_id`` named ``filename``."""

    rows = conn.execute(
        "select gmail_message_id from communications where tenant_id = %s and case_id = %s"
        " and direction = 'inbound' and gmail_message_id is not null order by occurred_at",
        (tenant_id, case_id),
    ).fetchall()
    for (message_id,) in rows:
        try:
            response = client.get(f"{GMAIL_MESSAGES_URL}/{message_id}", params={"format": "full"})
            message = response.json() if response.status_code == 200 else {}
        except (httpx.HTTPError, ValueError):
            continue
        payload = message.get("payload") if isinstance(message, Mapping) else None
        if not isinstance(payload, Mapping):
            continue
        for name, attachment_id in _attachments(payload):
            if name == filename:
                return fetch_attachment(client, message_id, attachment_id)
    return None


def backfill(tenant_id: UUID) -> int:
    """Convert one tenant's placeholder rows; returns how many were processed."""

    with tenant_connection(tenant_id) as conn:
        rows = conn.execute(
            "select id, customer_id, case_id, filename from documents"
            " where tenant_id = %s and source = 'email_attachment' and content = %s",
            (tenant_id, ATTACHMENT_PLACEHOLDER),
        ).fetchall()
        if not rows:
            return 0
        try:
            access_token = gmail_access_token(tenant_id)
        except GmailRequestError as exc:
            logger.warning("tenant %s: %d placeholder rows skipped (%s)", tenant_id, len(rows), exc)
            return 0

        converted = 0
        with httpx.Client(
            transport=gmail_replies._http_transport,
            timeout=10.0,
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        ) as client:
            for document_id, customer_id, case_id, filename in rows:
                blob = _find_blob(client, conn, tenant_id, case_id, filename)
                if blob is None:
                    logger.warning("document %s (%s): no Gmail bytes found", document_id, filename)
                    continue
                ingest_attachment(
                    conn, tenant_id, customer_id, case_id, filename, blob, document_id=document_id
                )
                converted += 1
        return converted


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    total = 0
    for tenant_id in tenant_ids():
        count = backfill(tenant_id)
        if count:
            logger.info("tenant %s: converted %d document(s)", tenant_id, count)
        total += count
    logger.info("backfill complete: %d document(s) converted", total)


if __name__ == "__main__":
    main()
