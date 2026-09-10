"""Gmail send handler (#52, sub-issue of #24; planning pack §2.2, golden rule 7).

Approval (#21) enqueues a `send_email` job carrying `case_id` +
`communication_id` once a human has approved (and optionally edited) a draft.
This module builds the RFC 2822 message, calls Gmail's `users.messages.send`,
and only then stores the returned message id on the communication — never
before a real 200, so a crashed or retried job can never claim a send that
did not happen.

Recipient resolution is deliberately narrow: the billing contact synced into
`contacts` for the invoice's customer, re-checked right before sending
(`_billing_contact` raises when none exists) so a send can never reach an
address this product did not itself sync — even if a caller's job payload
were ever tampered with, the recipient is never taken from it.

Per-recipient-domain throttling has no dedicated counter: `audit_log` already
records one `email_sent` event per real send with the recipient's domain, so
counting rows there in the last hour is the whole implementation and needs no
migration (`tenants.settings.max_sends_per_domain_hour`, default 20). An
over-limit send re-queues the job with a delay by writing `jobs` directly —
undoing `claim_one`'s attempt increment — rather than going through
`retry_or_fail`, so a busy domain can never run a job into the queue's
permanent-failure limit.

Threading: a new send never carries `threadId` in the request, so Gmail
starts a fresh thread ("thread new sends fresh" in the issue); threading
replies onto it is #25's job, not this one.
"""

from __future__ import annotations

import base64
import logging
from datetime import timedelta
from email.message import EmailMessage
from typing import Any
from uuid import UUID

import httpx
import psycopg

from ..audit import audit
from ..queue import Job
from .gmail import GmailRequestError, gmail_access_token
from .nylas import nylas_grant, send_via_nylas

logger = logging.getLogger(__name__)

GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
DEFAULT_MAX_SENDS_PER_DOMAIN_HOUR = 20
THROTTLE_RETRY_DELAY = timedelta(minutes=15)

# Tests replace this with httpx.MockTransport; production uses one explicit,
# auditable HTTP path (mirrors gmail.py / qbo.py / qbo_sync.py).
_http_transport: httpx.BaseTransport | None = None


class GmailSendError(GmailRequestError):
    """Raised when Gmail rejects or cannot complete a send request."""


class NonContactRecipientError(GmailSendError):
    """Raised when the resolved recipient is not a synced tenant contact."""


def _max_sends_per_domain_hour(conn: psycopg.Connection[Any], tenant_id: UUID) -> int:
    row = conn.execute("select settings from tenants where id = %s", (tenant_id,)).fetchone()
    value = (row[0] if row else {}).get(
        "max_sends_per_domain_hour", DEFAULT_MAX_SENDS_PER_DOMAIN_HOUR
    )
    return int(value)


def _domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].lower()


def _billing_contact(conn: psycopg.Connection[Any], tenant_id: UUID, customer_id: UUID) -> str:
    """The customer's billing contact — refuses to resolve anywhere else.

    This is a hard guard, not a convenience lookup: a customer with no billing
    contact, or one that is not flagged `is_billing`, refuses the send rather
    than falling back to any other address.
    """

    row = conn.execute(
        """
        select email from contacts
        where tenant_id = %s and customer_id = %s and is_billing = true
        order by id
        limit 1
        """,
        (tenant_id, customer_id),
    ).fetchone()
    if row is None:
        raise NonContactRecipientError(
            "Recipient is not present in the tenant's synced contacts"
        )
    return row[0]


def _sends_in_last_hour(conn: psycopg.Connection[Any], tenant_id: UUID, domain: str) -> int:
    row = conn.execute(
        """
        select count(*) from audit_log
        where tenant_id = %s and action = 'email_sent'
          and after ->> 'domain' = %s
          and at >= now() - interval '1 hour'
        """,
        (tenant_id, domain),
    ).fetchone()
    assert row is not None
    return int(row[0])


def _requeue_with_delay(conn: psycopg.Connection[Any], job: Job, delay: timedelta) -> None:
    """Defer a throttled job without counting it as a failed attempt.

    `claim_one` already incremented `attempts` before this handler ran;
    undoing that keeps a busy domain from ever exhausting the queue's
    permanent-failure limit. `process_one`'s subsequent `mark_done` targets
    `status = 'running'`, so it becomes a harmless no-op once this has moved
    the row back to `queued`.
    """

    conn.execute(
        """
        update jobs
        set status = 'queued', claimed_at = null, run_at = now() + %s,
            attempts = greatest(attempts - 1, 0)
        where id = %s and status = 'running'
        """,
        (delay, job.id),
    )


def _split_subject_and_body(sent_body: str) -> tuple[str, str]:
    prefix = "Subject: "
    if not sent_body.startswith(prefix):
        raise GmailSendError("Communication is missing its Subject: line")
    header, _, body = sent_body.partition("\n\n")
    return header[len(prefix) :].strip(), body


def _raw_message(to: str, subject: str, body: str) -> str:
    """Build the RFC 2822 message and base64url-encode it for `raw`.

    No `From` header: Gmail fills it in as the authenticated mailbox, and
    setting one ourselves risks a mismatch Gmail would reject.
    """

    message = EmailMessage()
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    return base64.urlsafe_b64encode(message.as_bytes()).decode()


def _send_via_gmail(
    tenant_id: UUID, recipient: str, subject: str, body: str
) -> tuple[str, str | None]:
    """Call Gmail's users.messages.send; returns (message_id, thread_id)."""

    raw = _raw_message(recipient, subject, body)
    access_token = gmail_access_token(tenant_id)
    try:
        with httpx.Client(transport=_http_transport, timeout=10.0) as client:
            response = client.post(
                GMAIL_SEND_URL,
                json={"raw": raw},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/json",
                },
            )
    except httpx.HTTPError as exc:
        raise GmailSendError("Gmail send request failed") from exc

    if response.status_code != 200:
        raise GmailSendError(f"Gmail rejected the send (status {response.status_code})")
    try:
        payload = response.json()
    except ValueError as exc:
        raise GmailSendError("Gmail send returned invalid JSON") from exc
    message_id = payload.get("id") if isinstance(payload, dict) else None
    thread_id = payload.get("threadId") if isinstance(payload, dict) else None
    if not isinstance(message_id, str) or not message_id:
        raise GmailSendError("Gmail send response omitted a message id")
    return message_id, thread_id if isinstance(thread_id, str) else None


def send_email(conn: psycopg.Connection[Any], job: Job) -> None:
    tenant_id = job.tenant_id
    case_id = UUID(str(job.payload["case_id"]))
    comm_id = UUID(str(job.payload["communication_id"]))

    row = conn.execute(
        """
        select c.sent_body, c.gmail_message_id, i.customer_id
        from communications c
        join collection_cases cc on cc.id = c.case_id
        join invoices i on i.id = cc.invoice_id
        where c.id = %s and c.case_id = %s and c.tenant_id = %s
        """,
        (comm_id, case_id, tenant_id),
    ).fetchone()
    if row is None:
        raise GmailSendError("send_email job references an unknown communication")
    sent_body, existing_message_id, customer_id = row
    if existing_message_id is not None:
        # A queued job outliving a completed send is a no-op, never a resend
        # — the stored id IS the proof this already happened.
        return
    if not sent_body:
        raise GmailSendError("Communication has no sent_body to send")

    recipient = _billing_contact(conn, tenant_id, customer_id)
    domain = _domain(recipient)

    limit = _max_sends_per_domain_hour(conn, tenant_id)
    if _sends_in_last_hour(conn, tenant_id, domain) >= limit:
        logger.info(
            "send_email throttled for tenant %s domain %s (limit %s); re-queued",
            tenant_id,
            domain,
            limit,
        )
        _requeue_with_delay(conn, job, THROTTLE_RETRY_DELAY)
        return

    subject, body = _split_subject_and_body(sent_body)

    # A connected Nylas grant (the tenant's own mailbox through Nylas, or a
    # Nylas-hosted one) wins over a Gmail connection: it is the newer, explicit
    # choice and needs no Google token of ours.
    grant = nylas_grant(conn, tenant_id)
    if grant is not None:
        message_id, thread_id = send_via_nylas(grant, to=recipient, subject=subject, body=body)
        mail_provider = "nylas"
    else:
        message_id, thread_id = _send_via_gmail(tenant_id, recipient, subject, body)
        mail_provider = "gmail"

    conn.execute(
        "update communications set gmail_message_id = %s, thread_id = %s,"
        " mail_provider = %s where id = %s",
        (message_id, thread_id, mail_provider, comm_id),
    )
    audit(
        conn,
        "system",
        None,
        "email_sent",
        "communication",
        comm_id,
        after={
            "gmail_message_id": message_id,
            "gmail_thread_id": thread_id,
            "mail_provider": mail_provider,
            "domain": domain,
        },
    )
