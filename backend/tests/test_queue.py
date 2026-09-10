"""Integration tests for the Postgres-backed worker queue."""

from __future__ import annotations

import os
from collections.abc import Iterator
from threading import Barrier, Thread
from uuid import UUID, uuid4

import psycopg
import pytest

from app.migrate import run
from app.queue import claim_one, enqueue, mark_done
from app.tenancy import admin_connection, tenant_connection
from app.worker import HANDLERS, process_one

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


@pytest.fixture
def queue_tenant() -> Iterator[UUID]:
    run(DATABASE_URL)
    tenant_id = uuid4()
    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, name) values (%s, %s)",
            (tenant_id, "Queue Test Tenant"),
        )

    yield tenant_id

    with admin_connection() as conn:
        conn.execute("delete from jobs where tenant_id = %s", (tenant_id,))
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        conn.execute("delete from tenants where id = %s", (tenant_id,))


def test_enqueue_claim_and_mark_done(queue_tenant: UUID) -> None:
    job_id: UUID
    with tenant_connection(queue_tenant) as conn:
        job_id = enqueue(conn, "test", {"value": "ok"}, queue_tenant)

    with tenant_connection(queue_tenant) as conn:
        claimed = claim_one(conn)
        assert claimed is not None
        assert claimed.id == job_id
        assert claimed.kind == "test"
        assert claimed.payload == {"value": "ok"}
        assert claimed.status == "running"
        assert claimed.attempts == 1
        mark_done(conn, claimed.id)

    with admin_connection() as conn:
        row = conn.execute(
            "select status, attempts, finished_at from jobs where id = %s",
            (job_id,),
        ).fetchone()
    assert row is not None
    assert row[0] == "done"
    assert row[1] == 1
    assert row[2] is not None


def test_two_concurrent_claimers_never_get_the_same_job(queue_tenant: UUID) -> None:
    with tenant_connection(queue_tenant) as conn:
        job_id = enqueue(conn, "concurrent", {}, queue_tenant)

    barrier = Barrier(2)
    claimed_ids: list[UUID | None] = []

    def claim() -> None:
        barrier.wait()
        with tenant_connection(queue_tenant) as conn:
            job = claim_one(conn)
            claimed_ids.append(job.id if job else None)

    threads = [Thread(target=claim), Thread(target=claim)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert claimed_ids.count(job_id) == 1
    assert claimed_ids.count(None) == 1


def test_a_failed_handler_commits_nothing_it_wrote(queue_tenant: UUID) -> None:
    """A handler that writes and then raises must leave NO trace of the write.

    `process_one` catches the handler's exception and turns it into queue state,
    so the `with tenant_connection(...)` block around it exits cleanly and
    psycopg COMMITS — taking every row the handler wrote before it raised. That
    is how a dispute row outlives the `transition()` that would have justified
    it (engine/disputes.py inserts, then transitions from a state the machine
    may refuse), leaving an orphan row, an unchanged case, and no audit row at
    all, because the audit write comes after the transition. Handlers must be
    atomic: all of the handler's writes, or none.
    """

    def writes_then_raises(conn: psycopg.Connection, job: object) -> None:
        conn.execute(
            "insert into jobs (tenant_id, kind, payload) values (%s, %s, %s::jsonb)",
            (queue_tenant, "side_effect_of_a_doomed_handler", "{}"),
        )
        raise RuntimeError("the transition this write depended on was refused")

    previous = HANDLERS.get("writes_then_raises")
    HANDLERS["writes_then_raises"] = writes_then_raises
    try:
        with tenant_connection(queue_tenant) as conn:
            enqueue(conn, "writes_then_raises", {}, queue_tenant)
        with tenant_connection(queue_tenant) as conn:
            assert process_one(conn)
    finally:
        if previous is None:
            HANDLERS.pop("writes_then_raises", None)
        else:
            HANDLERS["writes_then_raises"] = previous

    with admin_connection() as conn:
        orphans = conn.execute(
            "select count(*) from jobs where tenant_id = %s and kind = %s",
            (queue_tenant, "side_effect_of_a_doomed_handler"),
        ).fetchone()
    assert orphans is not None
    assert orphans[0] == 0, (
        "the failed handler's write was committed — handlers are not atomic, so a "
        "side effect can outlive the state change that justified it"
    )


def test_handler_failure_retries_then_audits_failed_job(queue_tenant: UUID) -> None:
    def raises(_conn: psycopg.Connection, _job: object) -> None:
        raise RuntimeError("handler exploded")

    previous = HANDLERS.get("always_fails")
    HANDLERS["always_fails"] = raises
    try:
        with tenant_connection(queue_tenant) as conn:
            job_id = enqueue(conn, "always_fails", {}, queue_tenant)

        for attempt in range(3):
            with tenant_connection(queue_tenant) as conn:
                assert process_one(conn)
                row = conn.execute(
                    "select status, attempts from jobs where id = %s",
                    (job_id,),
                ).fetchone()
                assert row is not None
                if attempt < 2:
                    conn.execute("update jobs set run_at = now() where id = %s", (job_id,))
                    assert row == ("queued", attempt + 1)
                else:
                    assert row == ("failed", 3)

        with admin_connection() as conn:
            row = conn.execute(
                "select status, attempts, last_error from jobs where id = %s",
                (job_id,),
            ).fetchone()
            audit_row = conn.execute(
                """
                select action, entity_type, entity_id, after
                from audit_log
                where tenant_id = %s and entity_id = %s
                """,
                (queue_tenant, job_id),
            ).fetchone()
        assert row == ("failed", 3, "handler exploded")
        assert audit_row is not None
        assert audit_row[:3] == ("job_failed", "job", job_id)
        assert audit_row[3]["status"] == "failed"
    finally:
        if previous is None:
            HANDLERS.pop("always_fails", None)
        else:
            HANDLERS["always_fails"] = previous
