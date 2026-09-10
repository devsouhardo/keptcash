"""Polling engine worker and the registries jobs plug into."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from .ai.classify import classify_reply
from .connectors.gmail_bounce import scan_bounces
from .connectors.gmail_replies import gmail_poll
from .connectors.gmail_send import send_email
from .connectors.nylas import nylas_poll
from .connectors.qbo_sync import qbo_sync
from .engine.cadence import run_cadence
from .engine.diagnose import diagnose_case, diagnose_case_llm
from .engine.disputes import flag_dispute
from .engine.draft import draft_email
from .engine.matching import match_payments
from .engine.opener import open_cases
from .engine.promises import record_promise, watch_promises
from .engine.route_reply import route_reply
from .queue import Job, claim_one, enqueue, mark_done, retry_or_fail
from .tenancy import admin_connection, tenant_connection

logger = logging.getLogger(__name__)

Handler = Callable[[psycopg.Connection[Any], Job], None]
HANDLERS: dict[str, Handler] = {
    "qbo_sync": qbo_sync,
    "open_cases": open_cases,
    "diagnose_case": diagnose_case,
    "diagnose_case_llm": diagnose_case_llm,
    "draft_email": draft_email,
    "run_cadence": run_cadence,
    "send_email": send_email,
    "scan_bounces": scan_bounces,
    "gmail_poll": gmail_poll,
    "nylas_poll": nylas_poll,
    "classify_reply": classify_reply,
    "route_reply": route_reply,
    "flag_dispute": flag_dispute,
    "record_promise": record_promise,
    "watch_promises": watch_promises,
    "match_payments": match_payments,
}
RECURRING: dict[str, timedelta] = {
    "qbo_sync": timedelta(minutes=5),
    "open_cases": timedelta(minutes=10),
    "scan_bounces": timedelta(minutes=10),
    "gmail_poll": timedelta(minutes=2),
    "nylas_poll": timedelta(minutes=2),
    "watch_promises": timedelta(days=1),
    "run_cadence": timedelta(hours=1),
    "match_payments": timedelta(minutes=5),
}
POLL_INTERVAL = timedelta(seconds=5)
# A burst (an approval fan-out, a sync that opens twenty cases) must not wait
# POLL_INTERVAL per job: each pass drains what is due, one transaction per job,
# capped so one tenant's backlog cannot starve the others.
MAX_JOBS_PER_PASS = 50

# ponytail: one polling worker is the current ceiling; more workers can be
# added without coordination because SKIP LOCKED makes claims independent.


def tenant_ids() -> list[UUID]:
    """List tenant identities before entering one scoped connection per tenant."""

    with admin_connection() as conn:
        rows = conn.execute("select id from tenants order by id").fetchall()
    return [row[0] for row in rows]


def process_one(
    conn: psycopg.Connection[Any], handlers: dict[str, Handler] | None = None
) -> bool:
    """Claim and run one job, returning whether work was found."""

    job = claim_one(conn)
    if job is None:
        return False

    registry = HANDLERS if handlers is None else handlers
    handler = registry.get(job.kind)
    try:
        if handler is None:
            raise LookupError(f"no handler registered for job kind {job.kind}")
        # The savepoint is what makes a handler ATOMIC. Without it, catching the
        # handler's exception below means this `with tenant_connection(...)`
        # block exits cleanly, so psycopg commits every row the handler wrote
        # before it raised. Handlers routinely write a side effect and only then
        # `transition()` the case that justifies it (engine/disputes.py,
        # engine/promises.py), and the audit row comes after the transition — so
        # a refused transition used to leave the row committed, the case
        # unchanged, and nothing in `audit_log` to explain either. All of a
        # handler's writes, or none.
        with conn.transaction():
            handler(conn, job)
    except Exception as error:
        # Handler failures become queue state, never worker process failures.
        # This runs OUTSIDE the savepoint, so the queue bookkeeping and its
        # audit row still commit while the handler's own writes are gone.
        logger.exception("job %s (%s) failed", job.id, job.kind)
        retry_or_fail(conn, job, error)
    else:
        mark_done(conn, job.id)
    return True


def schedule_tick(conn: psycopg.Connection[Any], tenant_id: UUID) -> int:
    """Ensure each recurring kind has at most one active scheduled job."""

    scheduled = 0
    now = datetime.now(UTC)
    for kind, interval in RECURRING.items():
        if kind == "qbo_sync":
            connected = conn.execute(
                """
                select 1
                from integrations
                where tenant_id = %s and provider = 'qbo' and status = 'connected'
                limit 1
                """,
                (tenant_id,),
            ).fetchone()
            if connected is None:
                continue
        active = conn.execute(
            """
            select id
            from jobs
            where tenant_id = %s and kind = %s and status in ('queued', 'running')
            order by run_at desc, id desc
            limit 1
            """,
            (tenant_id, kind),
        ).fetchone()
        if active is None:
            enqueue(conn, kind, {}, tenant_id, run_at=now + interval)
            scheduled += 1
    return scheduled


def run_once() -> int:
    """Run one polling pass across all tenants and their recurring schedules."""

    processed = 0
    for tenant_id in tenant_ids():
        for _ in range(MAX_JOBS_PER_PASS):
            with tenant_connection(tenant_id) as conn:
                if not process_one(conn):
                    break
            processed += 1
        with tenant_connection(tenant_id) as conn:
            schedule_tick(conn, tenant_id)
    return processed


def run_forever(poll_interval: timedelta = POLL_INTERVAL) -> None:
    """Poll until interrupted, keeping each pass independently transactional."""

    while True:
        run_once()
        time.sleep(poll_interval.total_seconds())


def main() -> None:
    run_forever()


if __name__ == "__main__":
    main()
