"""TDD coverage for notifications (issue #212, planning pack §8).

§8 names exactly 3 kinds: `approval_pending`, `manager_flag`, `sync_error`.
Each is exercised at its real trigger point — `transition()` into
AWAITING_APPROVAL, the day-30 `manager_flag` cadence step, and a real QBO
refresh failure — never via a synthetic insert straight into `notifications`.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app.auth import CurrentUser, current_user
from app.connectors.qbo import QBORequestError, qbo_access_token
from app.engine import cadence
from app.engine.cadence import run_cadence
from app.engine.state import SYSTEM, Event, transition
from app.main import app
from app.migrate import run
from app.queue import Job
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


@dataclass(frozen=True)
class TenantRoles:
    tenant_id: UUID
    staff: UUID
    manager: UUID
    admin: UUID


def _cleanup_tenant(tenant_id: UUID) -> None:
    with admin_connection() as conn:
        conn.execute("delete from notifications where tenant_id = %s", (tenant_id,))
        conn.execute("delete from jobs where tenant_id = %s", (tenant_id,))
        conn.execute("delete from collection_actions where tenant_id = %s", (tenant_id,))
        conn.execute("delete from integrations where tenant_id = %s", (tenant_id,))
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        conn.execute("delete from communications where tenant_id = %s", (tenant_id,))
        conn.execute("delete from collection_cases where tenant_id = %s", (tenant_id,))
        conn.execute("delete from invoices where tenant_id = %s", (tenant_id,))
        conn.execute("delete from customers where tenant_id = %s", (tenant_id,))
        conn.execute("delete from users where tenant_id = %s", (tenant_id,))
        conn.execute("delete from roles where tenant_id = %s", (tenant_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


@pytest.fixture
def make_tenant() -> Iterator[Callable[[str], TenantRoles]]:
    """Yield a factory creating a tenant with one staff, one manager, one admin user."""

    run(DATABASE_URL)
    created: list[UUID] = []

    def _make(name: str = "Notifications Test Tenant") -> TenantRoles:
        tenant_id = uuid4()
        role_ids: dict[str, UUID] = {}
        user_ids: dict[str, UUID] = {}
        with admin_connection() as conn:
            conn.execute(
                "insert into tenants (id, clerk_org_id, name) values (%s, %s, %s)",
                (tenant_id, f"org_{uuid4().hex}", name),
            )
            for role_name, rank in (("staff", 10), ("manager", 20), ("admin", 30)):
                role_id = uuid4()
                conn.execute(
                    """
                    insert into roles (id, tenant_id, clerk_role, name, rank)
                    values (%s, %s, %s, %s, %s)
                    """,
                    (role_id, tenant_id, f"org:{role_name}", role_name, rank),
                )
                role_ids[role_name] = role_id
            for role_name in ("staff", "manager", "admin"):
                user_id = uuid4()
                conn.execute(
                    """
                    insert into users (id, tenant_id, clerk_user_id, email, role_id)
                    values (%s, %s, %s, %s, %s)
                    """,
                    (
                        user_id,
                        tenant_id,
                        f"user_{uuid4().hex}",
                        f"{role_name}-{uuid4().hex}@dev.local",
                        role_ids[role_name],
                    ),
                )
                user_ids[role_name] = user_id
        created.append(tenant_id)
        return TenantRoles(
            tenant_id=tenant_id,
            staff=user_ids["staff"],
            manager=user_ids["manager"],
            admin=user_ids["admin"],
        )

    yield _make

    for tenant_id in created:
        _cleanup_tenant(tenant_id)


def _seed_case(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    *,
    assigned_to: UUID | None = None,
    state: str = "NEW",
) -> UUID:
    customer_id, invoice_id, case_id = uuid4(), uuid4(), uuid4()
    conn.execute(
        "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
        " values (%s, %s, %s, %s, now())",
        (customer_id, tenant_id, f"cust-{uuid4().hex}", "Acme"),
    )
    conn.execute(
        """
        insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                              balance_cents, issued_date, due_date, status, synced_at)
        values (%s, %s, %s, %s, 'INV-N', 10000, 10000, %s, %s, 'Open', now())
        """,
        (
            invoice_id,
            tenant_id,
            customer_id,
            f"inv-{uuid4().hex}",
            date(2026, 1, 1),
            date(2026, 2, 1),
        ),
    )
    conn.execute(
        "insert into collection_cases (id, tenant_id, invoice_id, state, assigned_to)"
        " values (%s, %s, %s, %s, %s)",
        (case_id, tenant_id, invoice_id, state, assigned_to),
    )
    return case_id


def _notifications(tenant_id: UUID, *, kind: str | None = None) -> list[dict[str, Any]]:
    with admin_connection() as conn:
        if kind is None:
            rows = conn.execute(
                "select user_id, kind, payload, read_at from notifications where tenant_id = %s",
                (tenant_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "select user_id, kind, payload, read_at from notifications"
                " where tenant_id = %s and kind = %s",
                (tenant_id, kind),
            ).fetchall()
    return [{"user_id": r[0], "kind": r[1], "payload": r[2], "read_at": r[3]} for r in rows]


# --------------------------------------------------------------- approval_pending


def test_draft_ready_with_assignee_notifies_only_that_user(
    make_tenant: Callable[[str], TenantRoles],
) -> None:
    tr = make_tenant()
    with admin_connection() as conn:
        case_id = _seed_case(conn, tr.tenant_id, assigned_to=tr.staff, state="DIAGNOSING")

    with tenant_connection(tr.tenant_id) as conn:
        transition(conn, case_id, Event.DRAFT_READY, actor=SYSTEM)

    rows = _notifications(tr.tenant_id, kind="approval_pending")
    assert {row["user_id"] for row in rows} == {tr.staff}
    assert all(row["payload"]["case_id"] == str(case_id) for row in rows)


def test_draft_ready_without_assignee_fans_out_to_managers_and_admins_not_staff(
    make_tenant: Callable[[str], TenantRoles],
) -> None:
    tr = make_tenant()
    with admin_connection() as conn:
        case_id = _seed_case(conn, tr.tenant_id, assigned_to=None, state="DIAGNOSING")

    with tenant_connection(tr.tenant_id) as conn:
        transition(conn, case_id, Event.DRAFT_READY, actor=SYSTEM)

    rows = _notifications(tr.tenant_id, kind="approval_pending")
    assert {row["user_id"] for row in rows} == {tr.manager, tr.admin}
    assert tr.staff not in {row["user_id"] for row in rows}


def test_transitions_that_do_not_reach_awaiting_approval_notify_nobody(
    make_tenant: Callable[[str], TenantRoles],
) -> None:
    tr = make_tenant()
    with admin_connection() as conn:
        case_id = _seed_case(conn, tr.tenant_id, state="NEW")

    with tenant_connection(tr.tenant_id) as conn:
        transition(conn, case_id, Event.DIAGNOSED, actor=SYSTEM)

    assert _notifications(tr.tenant_id) == []


# --------------------------------------------------------------------- manager_flag

ANCHOR = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _seed_contacted_case(
    conn: psycopg.Connection[Any], tenant_id: UUID, *, assigned_to: UUID | None = None
) -> UUID:
    case_id = _seed_case(conn, tenant_id, assigned_to=assigned_to, state="NEW")
    communication_id = uuid4()
    conn.execute(
        """
        insert into communications
          (id, tenant_id, case_id, direction, gmail_message_id, sent_body, occurred_at)
        values (%s, %s, %s, 'outbound', 'notif-sent', 'Subject: overdue', %s)
        """,
        (communication_id, tenant_id, case_id, ANCHOR),
    )
    conn.execute(
        """
        insert into audit_log
          (tenant_id, actor_type, action, entity_type, entity_id, after, at)
        values (%s, 'system', 'email_sent', 'communication', %s, %s, %s)
        """,
        (tenant_id, communication_id, Jsonb({"domain": "example.test"}), ANCHOR),
    )
    return case_id


def _job(tenant_id: UUID) -> Job:
    return Job(
        id=uuid4(),
        tenant_id=tenant_id,
        kind="run_cadence",
        payload={},
        run_at=datetime.now(UTC),
        claimed_at=None,
        finished_at=None,
        attempts=1,
        last_error=None,
        status="running",
    )


def _run_cadence_at(tenant_id: UUID, at: datetime) -> None:
    cadence._now = at
    try:
        with tenant_connection(tenant_id) as conn:
            run_cadence(conn, _job(tenant_id))
    finally:
        cadence._now = None


def test_day_30_manager_flag_step_notifies_assignee_only(
    make_tenant: Callable[[str], TenantRoles],
) -> None:
    tr = make_tenant()
    with admin_connection() as conn:
        case_id = _seed_contacted_case(conn, tr.tenant_id, assigned_to=tr.manager)
    with tenant_connection(tr.tenant_id) as conn:
        transition(conn, case_id, Event.DIAGNOSED, actor=SYSTEM)
        transition(conn, case_id, Event.DRAFT_READY, actor=SYSTEM)
        transition(conn, case_id, Event.SENT, actor=SYSTEM)

    _run_cadence_at(tr.tenant_id, ANCHOR + timedelta(days=30))

    rows = _notifications(tr.tenant_id, kind="manager_flag")
    assert {row["user_id"] for row in rows} == {tr.manager}


def test_day_30_manager_flag_step_without_assignee_fans_out_to_managers_and_admins(
    make_tenant: Callable[[str], TenantRoles],
) -> None:
    tr = make_tenant()
    with admin_connection() as conn:
        case_id = _seed_contacted_case(conn, tr.tenant_id, assigned_to=None)
    with tenant_connection(tr.tenant_id) as conn:
        transition(conn, case_id, Event.DIAGNOSED, actor=SYSTEM)
        transition(conn, case_id, Event.DRAFT_READY, actor=SYSTEM)
        transition(conn, case_id, Event.SENT, actor=SYSTEM)

    _run_cadence_at(tr.tenant_id, ANCHOR + timedelta(days=30))

    rows = _notifications(tr.tenant_id, kind="manager_flag")
    assert {row["user_id"] for row in rows} == {tr.manager, tr.admin}
    assert tr.staff not in {row["user_id"] for row in rows}


# ---------------------------------------------------------------------- sync_error


@pytest.fixture
def qbo_fixture(
    monkeypatch: pytest.MonkeyPatch, make_tenant: Callable[[str], TenantRoles]
) -> TenantRoles:
    encryption_key = Fernet.generate_key()
    monkeypatch.setenv("APP_ENCRYPTION_KEY", encryption_key.decode())
    monkeypatch.setenv("QBO_CLIENT_ID", "qbo-client-id")
    monkeypatch.setenv("QBO_CLIENT_SECRET", "qbo-client-secret")
    monkeypatch.setenv("QBO_ENVIRONMENT", "sandbox")
    monkeypatch.setenv("QBO_REDIRECT_URI", "http://localhost:8000/integrations/qbo/callback")
    return make_tenant("QBO Notifications Test Tenant")


def _as(tr: TenantRoles, role: str) -> CurrentUser:
    user_id = getattr(tr, role)
    return CurrentUser(
        id=user_id,
        tenant_id=tr.tenant_id,
        clerk_user_id=f"qbo-{role}",
        email=f"qbo-{role}@dev.local",
        clerk_role=f"org:{role}",
    )


def test_qbo_refresh_failure_notifies_every_admin_not_managers_or_staff(
    qbo_fixture: TenantRoles, monkeypatch: pytest.MonkeyPatch
) -> None:
    tr = qbo_fixture
    stage = {"refresh_fails": False}

    def token_endpoint(request: httpx.Request) -> httpx.Response:
        values = {
            pair.split("=", 1)[0]: pair.split("=", 1)[1]
            for pair in request.content.decode().split("&")
        }
        if values["grant_type"] == "refresh_token" and stage["refresh_fails"]:
            return httpx.Response(400, json={"error": "invalid_grant"})
        return httpx.Response(
            200,
            json={
                "access_token": "access",
                "refresh_token": "refresh",
                "token_type": "bearer",
                "expires_in": 0,
                "x_refresh_token_expires_in": 86400,
            },
        )

    monkeypatch.setattr("app.connectors.qbo._http_transport", httpx.MockTransport(token_endpoint))

    app.dependency_overrides[current_user] = lambda: _as(tr, "admin")
    try:
        client = TestClient(app)
        state = client.post("/integrations/qbo/connect").json()["state"]
        client.get(
            "/integrations/qbo/callback",
            params={"code": "c", "state": state, "realmId": "123456789"},
        )
    finally:
        app.dependency_overrides.pop(current_user, None)

    stage["refresh_fails"] = True
    with pytest.raises(QBORequestError):
        qbo_access_token(tr.tenant_id)

    rows = _notifications(tr.tenant_id, kind="sync_error")
    assert {row["user_id"] for row in rows} == {tr.admin}


# ------------------------------------------------------------------------- API


def _seed_notification(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    user_id: UUID,
    *,
    kind: str = "approval_pending",
    read_at: datetime | None = None,
    created_at: datetime | None = None,
) -> UUID:
    notification_id = uuid4()
    conn.execute(
        """
        insert into notifications (id, tenant_id, user_id, kind, payload, read_at, created_at)
        values (%s, %s, %s, %s, %s::jsonb, %s, coalesce(%s, now()))
        """,
        (notification_id, tenant_id, user_id, kind, Jsonb({}), read_at, created_at),
    )
    return notification_id


def _client_as(user_id: UUID, tenant_id: UUID) -> TestClient:
    app.dependency_overrides[current_user] = lambda: CurrentUser(
        id=user_id,
        tenant_id=tenant_id,
        clerk_user_id="user_test",
        email="test@dev.local",
        clerk_role="org:staff",
    )
    return TestClient(app)


def test_get_notifications_returns_only_callers_own_rows_unread_first(
    make_tenant: Callable[[str], TenantRoles],
) -> None:
    tr = make_tenant()
    with admin_connection() as conn:
        older_unread = _seed_notification(
            conn, tr.tenant_id, tr.staff, created_at=ANCHOR - timedelta(hours=2)
        )
        newer_read = _seed_notification(
            conn,
            tr.tenant_id,
            tr.staff,
            read_at=ANCHOR,
            created_at=ANCHOR - timedelta(hours=1),
        )
        newest_unread = _seed_notification(conn, tr.tenant_id, tr.staff, created_at=ANCHOR)
        # Someone else's notification must never be returned.
        _seed_notification(conn, tr.tenant_id, tr.manager, created_at=ANCHOR)

    try:
        client = _client_as(tr.staff, tr.tenant_id)
        response = client.get("/notifications")
    finally:
        app.dependency_overrides.pop(current_user, None)

    assert response.status_code == 200
    body = response.json()
    ids = [item["id"] for item in body["items"]]
    assert ids == [str(newest_unread), str(older_unread), str(newer_read)]


def test_post_notifications_read_sets_read_at_and_is_idempotent(
    make_tenant: Callable[[str], TenantRoles],
) -> None:
    tr = make_tenant()
    with admin_connection() as conn:
        notification_id = _seed_notification(conn, tr.tenant_id, tr.staff)

    try:
        client = _client_as(tr.staff, tr.tenant_id)
        first = client.post(f"/notifications/{notification_id}/read")
        assert first.status_code == 200
        first_read_at = first.json()["read_at"]
        assert first_read_at is not None

        second = client.post(f"/notifications/{notification_id}/read")
        assert second.status_code == 200
        assert second.json()["read_at"] == first_read_at
    finally:
        app.dependency_overrides.pop(current_user, None)

    with admin_connection() as conn:
        row = conn.execute(
            "select read_at from notifications where id = %s", (notification_id,)
        ).fetchone()
    assert row is not None and row[0] is not None


def test_post_notifications_read_for_someone_elses_notification_404s(
    make_tenant: Callable[[str], TenantRoles],
) -> None:
    tr = make_tenant()
    with admin_connection() as conn:
        notification_id = _seed_notification(conn, tr.tenant_id, tr.manager)

    try:
        client = _client_as(tr.staff, tr.tenant_id)
        response = client.post(f"/notifications/{notification_id}/read")
    finally:
        app.dependency_overrides.pop(current_user, None)

    assert response.status_code == 404
