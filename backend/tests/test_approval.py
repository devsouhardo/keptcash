"""Approval queue API (#21): approve-send / reject-draft, the human-send gate."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.auth import CurrentUser, current_user
from app.engine.state import SYSTEM, Event, transition
from app.main import app
from app.migrate import run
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

DRAFT = "Subject: Invoice INV-7\n\nHi Acme Co, invoice INV-7 for $500.00 is overdue.\n"


class Queue:
    """A tenant with a staff user and one case sitting in AWAITING_APPROVAL."""

    def __init__(self) -> None:
        run(DATABASE_URL)
        self.tenant_id, self.user_id, role_id = uuid4(), uuid4(), uuid4()
        customer_id, self.invoice_id = uuid4(), uuid4()
        self.case_id, self.comm_id = uuid4(), uuid4()
        with admin_connection() as conn:
            conn.execute(
                "insert into tenants (id, clerk_org_id, name) values (%s, %s, %s)",
                (self.tenant_id, f"org_{uuid4().hex}", "Approval Tenant"),
            )
            conn.execute(
                "insert into roles (id, tenant_id, clerk_role, name, rank)"
                " values (%s, %s, 'org:staff', 'staff', 10)",
                (role_id, self.tenant_id),
            )
            conn.execute(
                "insert into users (id, tenant_id, clerk_user_id, email, role_id)"
                " values (%s, %s, %s, %s, %s)",
                (self.user_id, self.tenant_id, f"user_{uuid4().hex}", "s@dev.local", role_id),
            )
            conn.execute(
                "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
                " values (%s, %s, 'c', 'Acme Co', now())",
                (customer_id, self.tenant_id),
            )
            conn.execute(
                """
                insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                      balance_cents, issued_date, due_date, status, synced_at)
                values (%s, %s, %s, 'i', 'INV-7', 50000, 50000, %s, %s, 'Open', now())
                """,
                (self.invoice_id, self.tenant_id, customer_id, date(2026, 6, 1), date(2026, 7, 1)),
            )
            conn.execute(
                "insert into collection_cases (id, tenant_id, invoice_id, blocker_type,"
                " blocker_confidence) values (%s, %s, %s, 'forgetfulness', 0.8)",
                (self.case_id, self.tenant_id, self.invoice_id),
            )
            conn.execute(
                "insert into communications (id, tenant_id, case_id, direction, draft_body)"
                " values (%s, %s, %s, 'outbound', %s)",
                (self.comm_id, self.tenant_id, self.case_id, DRAFT),
            )
        with tenant_connection(self.tenant_id) as conn:
            transition(conn, self.case_id, Event.DIAGNOSED, actor=SYSTEM)
            transition(conn, self.case_id, Event.DRAFT_READY, actor=SYSTEM)

    @contextmanager
    def client(self) -> Iterator[TestClient]:
        app.dependency_overrides[current_user] = lambda: CurrentUser(
            id=self.user_id,
            tenant_id=self.tenant_id,
            clerk_user_id="user_test",
            email="s@dev.local",
            clerk_role="org:staff",
        )
        try:
            yield TestClient(app)
        finally:
            app.dependency_overrides.pop(current_user, None)

    def state(self) -> str:
        with admin_connection() as conn:
            row = conn.execute(
                "select state from collection_cases where id = %s", (self.case_id,)
            ).fetchone()
        assert row is not None
        return row[0]

    def communication(self) -> tuple[Any, ...]:
        with admin_connection() as conn:
            row = conn.execute(
                "select draft_body, sent_body, reject_reason from communications where id = %s",
                (self.comm_id,),
            ).fetchone()
        assert row is not None
        return row

    def approvals(self) -> list[tuple[Any, ...]]:
        with admin_connection() as conn:
            return conn.execute(
                "select action_type, decided_by, decision, was_edited, reason, communication_id"
                " from approvals where case_id = %s order by decided_at",
                (self.case_id,),
            ).fetchall()

    def jobs(self, kind: str) -> list[dict[str, object]]:
        with admin_connection() as conn:
            rows = conn.execute(
                "select payload from jobs where tenant_id = %s and kind = %s",
                (self.tenant_id, kind),
            ).fetchall()
        return [row[0] for row in rows]

    def audit_actions(self) -> list[str]:
        with admin_connection() as conn:
            rows = conn.execute(
                "select action from audit_log where tenant_id = %s order by id", (self.tenant_id,)
            ).fetchall()
        return [row[0] for row in rows]

    def cleanup(self) -> None:
        with admin_connection() as conn:
            conn.execute("alter table audit_log disable trigger audit_log_append_only")
            try:
                conn.execute("delete from audit_log where tenant_id = %s", (self.tenant_id,))
            finally:
                conn.execute("alter table audit_log enable trigger audit_log_append_only")
            for table in (
                "jobs", "approvals", "communications", "collection_cases", "invoices",
                "customers", "users", "roles",
            ):
                conn.execute(f"delete from {table} where tenant_id = %s", (self.tenant_id,))
            conn.execute("delete from tenants where id = %s", (self.tenant_id,))


@pytest.fixture
def q() -> Iterator[Queue]:
    queue = Queue()
    yield queue
    queue.cleanup()


def test_approve_from_wrong_state_is_409(q: Queue) -> None:
    with tenant_connection(q.tenant_id) as conn:
        transition(conn, q.case_id, Event.RETRY, actor=SYSTEM)  # back to DIAGNOSING
    with q.client() as client:
        r = client.post(f"/cases/{q.case_id}/approve-send", json={})
        assert r.status_code == 409
        assert r.json()["detail"] == {"code": "invalid_state", "state": "DIAGNOSING"}
        r = client.post(f"/cases/{q.case_id}/reject-draft", json={"reason": "no"})
        assert r.status_code == 409
    assert q.approvals() == []


def test_approve_with_edit_records_diff_and_sends(q: Queue) -> None:
    edited = DRAFT.replace("Hi Acme Co", "Dear Acme Co team")
    with q.client() as client:
        r = client.post(
            f"/cases/{q.case_id}/approve-send",
            json={"edited_draft": edited},
            headers={"Idempotency-Key": "k-1"},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "CONTACTED"
    assert body["decision"] == "approved"
    assert body["was_edited"] is True
    assert body["chars_changed"] > 0
    assert body["communication_id"] == str(q.comm_id)

    draft_body, sent_body, _ = q.communication()
    assert draft_body == DRAFT and sent_body == edited
    assert q.approvals() == [("send_email", q.user_id, "approved", True, None, q.comm_id)]
    assert q.jobs("send_email") == [
        {"case_id": str(q.case_id), "communication_id": str(q.comm_id)}
    ]
    assert q.state() == "CONTACTED"
    assert q.audit_actions()[-2:] == ["approval_decided", "case_transition"]


def test_approve_without_edit_sends_the_draft_verbatim(q: Queue) -> None:
    with q.client() as client:
        r = client.post(f"/cases/{q.case_id}/approve-send", json={})
    assert r.status_code == 200
    assert r.json()["was_edited"] is False and r.json()["chars_changed"] == 0
    assert q.communication()[1] == DRAFT
    assert q.approvals()[0][3] is False


def test_blank_edit_is_rejected(q: Queue) -> None:
    with q.client() as client:
        r = client.post(f"/cases/{q.case_id}/approve-send", json={"edited_draft": "  \n "})
    assert r.status_code == 422
    assert q.state() == "AWAITING_APPROVAL"


def test_reject_stores_reason_and_rediagnoses(q: Queue) -> None:
    with q.client() as client:
        r = client.post(f"/cases/{q.case_id}/reject-draft", json={"reason": "Too pushy"})
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "DIAGNOSING" and r.json()["decision"] == "rejected"
    assert q.communication()[2] == "Too pushy"
    assert q.approvals() == [("send_email", q.user_id, "rejected", None, "Too pushy", q.comm_id)]
    assert q.jobs("diagnose_case") == [{"case_id": str(q.case_id)}]
    assert q.jobs("send_email") == []
    assert q.state() == "DIAGNOSING"
    assert "approval_decided" in q.audit_actions()


def test_reject_requires_a_reason(q: Queue) -> None:
    with q.client() as client:
        assert client.post(f"/cases/{q.case_id}/reject-draft", json={}).status_code == 422
        r = client.post(f"/cases/{q.case_id}/reject-draft", json={"reason": "   "})
        assert r.status_code == 422
    assert q.state() == "AWAITING_APPROVAL"


def test_idempotency_key_replays_the_original_result(q: Queue) -> None:
    headers = {"Idempotency-Key": "abc-123"}
    with q.client() as client:
        first = client.post(
            f"/cases/{q.case_id}/approve-send", json={"edited_draft": DRAFT + "Thanks.\n"},
            headers=headers,
        )
        assert first.status_code == 200
        # State is now CONTACTED, which would 409 — the replay must short-circuit that.
        second = client.post(
            f"/cases/{q.case_id}/approve-send", json={"edited_draft": "something else"},
            headers=headers,
        )
    assert second.status_code == 200
    assert second.json() == first.json()
    assert len(q.approvals()) == 1
    assert len(q.jobs("send_email")) == 1
    assert q.communication()[1] == DRAFT + "Thanks.\n"


def test_case_detail_carries_the_draft(q: Queue) -> None:
    with q.client() as client:
        detail = client.get(f"/cases/{q.case_id}").json()
    assert detail["state"] == "AWAITING_APPROVAL"
    assert detail["draft"] == {
        "communication_id": str(q.comm_id),
        "draft_body": DRAFT,
        "sent_body": None,
        "reject_reason": None,
    }
    assert detail["blocker_type"] == "forgetfulness"
