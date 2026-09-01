import os
from datetime import UTC, datetime
from uuid import UUID, uuid4

import psycopg
import pytest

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
def tenants() -> tuple[UUID, UUID]:
    tenant_one = uuid4()
    tenant_two = uuid4()
    now = datetime.now(UTC)

    run(DATABASE_URL)
    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, name) values (%s, %s), (%s, %s)",
            (tenant_one, "Tenant One", tenant_two, "Tenant Two"),
        )
        conn.execute(
            """
            insert into customers (id, tenant_id, qbo_id, name, synced_at)
            values (%s, %s, %s, %s, %s), (%s, %s, %s, %s, %s)
            """,
            (
                uuid4(),
                tenant_one,
                f"qbo-{tenant_one}",
                "Customer One",
                now,
                uuid4(),
                tenant_two,
                f"qbo-{tenant_two}",
                "Customer Two",
                now,
            ),
        )

    yield tenant_one, tenant_two

    with admin_connection() as conn:
        conn.execute("delete from customers where tenant_id in (%s, %s)", (tenant_one, tenant_two))
        conn.execute("delete from tenants where id in (%s, %s)", (tenant_one, tenant_two))


def test_tenant_connection_isolates_selects_and_rejects_cross_tenant_insert(
    tenants: tuple[UUID, UUID],
) -> None:
    tenant_one, tenant_two = tenants

    with tenant_connection(tenant_one) as conn:
        rows = conn.execute("select name from customers order by name").fetchall()

    assert rows == [("Customer One",)]

    with tenant_connection(tenant_two) as conn:
        rows = conn.execute("select name from customers order by name").fetchall()

    assert rows == [("Customer Two",)]

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with tenant_connection(tenant_one) as conn:
            conn.execute(
                """
                insert into customers (tenant_id, qbo_id, name, synced_at)
                values (%s, %s, %s, %s)
                """,
                (tenant_two, f"qbo-wrong-{uuid4()}", "Wrong Tenant", datetime.now(UTC)),
            )
