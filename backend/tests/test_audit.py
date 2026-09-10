"""TDD coverage for append-only audit writes and the manager audit API."""

from __future__ import annotations

import os
from collections.abc import Iterator
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.audit import audit
from app.auth import CurrentUser, current_user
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


@pytest.fixture
def audit_fixture() -> Iterator[dict[str, object]]:
    run(DATABASE_URL)
    tenant_id = uuid4()
    org_id = f"org_audit_{uuid4().hex}"
    users = {
        "staff": {
            "db_id": uuid4(),
            "clerk_id": f"user_staff_{uuid4().hex}",
            "email": f"staff-{uuid4().hex}@dev.local",
        },
        "manager": {
            "db_id": uuid4(),
            "clerk_id": f"user_manager_{uuid4().hex}",
            "email": f"manager-{uuid4().hex}@dev.local",
        },
    }
    roles: dict[str, UUID] = {}

    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, clerk_org_id, name) values (%s, %s, %s)",
            (tenant_id, org_id, "Audit Test Tenant"),
        )
        for name, rank in (("staff", 10), ("manager", 20)):
            role_id = uuid4()
            roles[name] = role_id
            conn.execute(
                """
                insert into roles (id, tenant_id, clerk_role, name, rank)
                values (%s, %s, %s, %s, %s)
                """,
                (role_id, tenant_id, f"org:{name}", name, rank),
            )
        for name, user in users.items():
            conn.execute(
                """
                insert into users (id, tenant_id, clerk_user_id, email, role_id)
                values (%s, %s, %s, %s, %s)
                """,
                (user["db_id"], tenant_id, user["clerk_id"], user["email"], roles[name]),
            )

    yield {"tenant_id": tenant_id, "users": users}

    with admin_connection() as conn:
        # Tests need to remove their tenant after proving that normal DELETEs fail.
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        conn.execute("delete from users where tenant_id = %s", (tenant_id,))
        conn.execute("delete from roles where tenant_id = %s", (tenant_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


def _as_user(fixture: dict[str, object], role: str) -> CurrentUser:
    users = fixture["users"]
    assert isinstance(users, dict)
    user = users[role]
    assert isinstance(user, dict)
    return CurrentUser(
        id=user["db_id"],
        tenant_id=fixture["tenant_id"],
        clerk_user_id=user["clerk_id"],
        email=user["email"],
        clerk_role=f"org:{role}",
    )


def _audit_response(fixture: dict[str, object], role: str, query: str):
    app.dependency_overrides[current_user] = lambda: _as_user(fixture, role)
    try:
        return TestClient(app).get(f"/audit?{query}")
    finally:
        app.dependency_overrides.pop(current_user, None)


def test_audit_helper_writes_snapshots_and_mutations_raise(
    audit_fixture: dict[str, object],
) -> None:
    tenant_id = audit_fixture["tenant_id"]
    users = audit_fixture["users"]
    assert isinstance(users, dict)
    manager = users["manager"]
    assert isinstance(manager, dict)
    entity_id = uuid4()

    with tenant_connection(tenant_id) as conn:
        audit(
            conn,
            "user",
            manager["db_id"],
            "invoice_contacted",
            "invoice",
            entity_id,
            before={"state": "NEW"},
            after={"state": "CONTACTED"},
        )

    with admin_connection() as conn:
        row = conn.execute(
            """
            select actor_type, actor_id, action, entity_type, entity_id, before, after
            from audit_log
            where tenant_id = %s and entity_id = %s
            """,
            (tenant_id, entity_id),
        ).fetchone()
    assert row == (
        "user",
        manager["db_id"],
        "invoice_contacted",
        "invoice",
        entity_id,
        {"state": "NEW"},
        {"state": "CONTACTED"},
    )

    with pytest.raises(psycopg.errors.RaiseException):
        with admin_connection() as conn:
            conn.execute(
                "update audit_log set action = 'tampered' where tenant_id = %s",
                (tenant_id,),
            )

    with pytest.raises(psycopg.errors.RaiseException):
        with admin_connection() as conn:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))


def test_manager_can_read_newest_first_with_cursor_but_staff_is_forbidden(
    audit_fixture: dict[str, object],
) -> None:
    tenant_id = audit_fixture["tenant_id"]
    users = audit_fixture["users"]
    assert isinstance(users, dict)
    manager = users["manager"]
    assert isinstance(manager, dict)
    entity_id = uuid4()

    with tenant_connection(tenant_id) as conn:
        for action in ("older", "middle", "newer"):
            audit(conn, "system", None, action, "invoice", entity_id)

    query = f"entity_type=invoice&entity_id={entity_id}&limit=2"
    response = _audit_response(audit_fixture, "manager", query)

    assert response.status_code == 200
    payload = response.json()
    assert [item["action"] for item in payload["items"]] == ["newer", "middle"]
    assert payload["next_cursor"]

    next_response = _audit_response(
        audit_fixture,
        "manager",
        f"{query}&cursor={payload['next_cursor']}",
    )
    assert next_response.status_code == 200
    assert [item["action"] for item in next_response.json()["items"]] == ["older"]

    forbidden = _audit_response(audit_fixture, "staff", query)
    assert forbidden.status_code == 403


def test_audit_timestamp_is_monotonic_with_id_across_overlapping_transactions(
    audit_fixture: dict[str, object],
) -> None:
    tenant_id = audit_fixture["tenant_id"]
    entity_id = uuid4()

    # The first transaction starts before the second one, but its insert is
    # deliberately delayed until after the second transaction commits. This
    # is the ordering that transaction-scoped now() gets wrong: the later id
    # receives the earlier transaction start time.
    with tenant_connection(tenant_id) as first_conn:
        with tenant_connection(tenant_id) as second_conn:
            audit(second_conn, "system", None, "second", "invoice", entity_id)
        audit(first_conn, "system", None, "first", "invoice", entity_id)

    with admin_connection() as conn:
        rows = conn.execute(
            'select id, "at" from audit_log where tenant_id = %s and entity_id = %s order by id',
            (tenant_id, entity_id),
        ).fetchall()

    assert len(rows) == 2
    assert rows[0][1] <= rows[1][1]


def test_nul_byte_in_a_text_filter_is_a_400_not_a_500(
    audit_fixture: dict[str, object],
) -> None:
    """psycopg refuses NUL bytes client-side (`DataError`); the API must not 500 on them."""
    response = _audit_response(audit_fixture, "manager", "entity_type=%00")
    assert response.status_code == 400
    assert "NUL" in response.json()["detail"]
