"""One place an inbound customer email becomes a `communications` row (#140).

Gmail polling (#25) and the Nylas poll both land here after they have fetched
a message and its attachment bytes. The row, the attachment ingestion, the
`reply_ingested` audit event and the `classify_reply` job are identical for
every mailbox provider, so there is exactly one implementation of them.

The message body is stored as untrusted data (golden rule 6): nothing here
interprets it; classification (#26) and diagnosis quote it into prompts as
untrusted data only.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from ..audit import audit
from ..documents import ingest_attachment
from ..queue import enqueue

# Kept for a Gmail attachment whose bytes could not be fetched; the row still
# records that a file arrived so the backfill (#61) can retry it.
ATTACHMENT_PLACEHOLDER = "email attachment stored; content extraction deferred (#33)"


def already_stored(conn: psycopg.Connection[Any], tenant_id: UUID, message_id: str) -> bool:
    row = conn.execute(
        "select 1 from communications where tenant_id = %s and gmail_message_id = %s",
        (tenant_id, message_id),
    ).fetchone()
    return row is not None


def customer_for_case(conn: psycopg.Connection[Any], tenant_id: UUID, case_id: UUID) -> UUID:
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


def store_inbound(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    case_id: UUID,
    *,
    message_id: str,
    body: str,
    attachments: list[tuple[str, bytes | None]],
    thread_id: str | None = None,
) -> UUID:
    """Store one inbound message on its case and queue classification.

    `attachments` pairs each filename with its bytes, or None when the
    provider could not hand them over; the placeholder row keeps the fact
    that a file arrived. Returns the new communication id.
    """

    row = conn.execute(
        """
        insert into communications
            (tenant_id, case_id, direction, gmail_message_id, thread_id, sent_body)
        values (%s, %s, 'inbound', %s, %s, %s)
        returning id
        """,
        (tenant_id, case_id, message_id, thread_id, body),
    ).fetchone()
    assert row is not None
    comm_id: UUID = row[0]

    customer_id = customer_for_case(conn, tenant_id, case_id)
    conn.execute(
        """
        insert into documents (tenant_id, customer_id, case_id, source, content)
        values (%s, %s, %s, 'email_body', %s)
        """,
        (tenant_id, customer_id, case_id, body),
    )

    if attachments:
        for filename, blob in attachments:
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
            "thread_id": thread_id,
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
    return comm_id
