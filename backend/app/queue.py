"""Tenant-scoped Postgres job queue primitives."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from .audit import audit

MAX_ATTEMPTS = 3
RETRY_BACKOFF = (timedelta(seconds=1), timedelta(seconds=5))


@dataclass(frozen=True)
class Job:
    """A claimed or queued job, with facts copied from its database row."""

    id: UUID
    tenant_id: UUID
    kind: str
    payload: dict[str, object]
    run_at: datetime
    claimed_at: datetime | None
    finished_at: datetime | None
    attempts: int
    last_error: str | None
    status: str


def _job(row: tuple[object, ...]) -> Job:
    (
        job_id,
        tenant_id,
        kind,
        payload,
        run_at,
        claimed_at,
        finished_at,
        attempts,
        last_error,
        status,
    ) = row
    assert isinstance(job_id, UUID)
    assert isinstance(tenant_id, UUID)
    assert isinstance(kind, str)
    assert isinstance(payload, dict)
    assert isinstance(run_at, datetime)
    assert claimed_at is None or isinstance(claimed_at, datetime)
    assert finished_at is None or isinstance(finished_at, datetime)
    assert isinstance(attempts, int)
    assert last_error is None or isinstance(last_error, str)
    assert isinstance(status, str)
    return Job(
        id=job_id,
        tenant_id=tenant_id,
        kind=kind,
        payload=payload,
        run_at=run_at,
        claimed_at=claimed_at,
        finished_at=finished_at,
        attempts=attempts,
        last_error=last_error,
        status=status,
    )


def enqueue(
    conn: psycopg.Connection[Any],
    kind: str,
    payload: Mapping[str, object],
    tenant_id: UUID,
    run_at: datetime | None = None,
) -> UUID:
    """Insert a queued job into the caller's tenant-scoped transaction.

    Without `run_at` the row takes the column default, `now()` — the
    transaction's start time. A Python `datetime.now()` here would be a few
    microseconds *later* than that, so `claim_one` (`run_at <= now()`) in the
    same transaction would never see the job.
    """

    row = conn.execute(
        """
        insert into jobs (tenant_id, kind, payload, run_at)
        values (%s, %s, %s, coalesce(%s, now()))
        returning id
        """,
        (tenant_id, kind, Jsonb(dict(payload)), run_at),
    ).fetchone()
    assert row is not None
    assert isinstance(row[0], UUID)
    return row[0]


def claim_one(conn: psycopg.Connection[Any]) -> Job | None:
    """Atomically claim the next due job visible to this tenant connection."""

    row = conn.execute(
        """
        with next_job as (
          select id
          from jobs
          where status = 'queued' and run_at <= now()
          order by run_at, id
          for update skip locked
          limit 1
        )
        update jobs as j
        set status = 'running', claimed_at = now(), attempts = j.attempts + 1
        from next_job
        where j.id = next_job.id
        returning j.id, j.tenant_id, j.kind, j.payload, j.run_at,
                  j.claimed_at, j.finished_at, j.attempts, j.last_error, j.status
        """
    ).fetchone()
    return _job(row) if row is not None else None


def mark_done(conn: psycopg.Connection[Any], job_id: UUID) -> None:
    """Mark a currently running job successful in the caller's transaction."""

    conn.execute(
        """
        update jobs
        set status = 'done', finished_at = now()
        where id = %s and status = 'running'
        """,
        (job_id,),
    )


def retry_or_fail(
    conn: psycopg.Connection[Any], job: Job, error: BaseException | str
) -> None:
    """Retry a failed attempt with backoff, or permanently fail and audit it."""

    last_error = str(error)
    if not last_error:
        last_error = type(error).__name__ if isinstance(error, BaseException) else "job failed"

    if job.attempts < MAX_ATTEMPTS:
        delay = RETRY_BACKOFF[min(job.attempts - 1, len(RETRY_BACKOFF) - 1)]
        conn.execute(
            """
            update jobs
            set status = 'queued', claimed_at = null,
                run_at = now() + %s, last_error = %s
            where id = %s and status = 'running'
            """,
            (delay, last_error, job.id),
        )
        return

    updated = conn.execute(
        """
        update jobs
        set status = 'failed', finished_at = now(), last_error = %s
        where id = %s and status = 'running'
        """,
        (last_error, job.id),
    )
    if updated.rowcount == 1:
        audit(
            conn,
            "system",
            None,
            "job_failed",
            "job",
            job.id,
            before={"status": "running", "attempts": job.attempts},
            after={"status": "failed", "attempts": job.attempts, "last_error": last_error},
        )


# Explicit aliases keep the queue API easy to discover for worker callers.
complete = mark_done
fail_or_retry = retry_or_fail
