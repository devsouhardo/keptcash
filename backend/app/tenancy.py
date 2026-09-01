"""Tenant-scoped and administrative database connections."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

import psycopg

DEFAULT_DATABASE_URL = "postgresql://app:app@localhost:5433/keptcash"


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)


def admin_connection() -> psycopg.Connection:
    """Open an unscoped connection for migrations and development seeds only."""
    return psycopg.connect(_database_url())


@contextmanager
def tenant_connection(tenant_id: UUID | str) -> Iterator[psycopg.Connection]:
    """Yield a connection scoped to ``tenant_id`` for one transaction."""
    with admin_connection() as conn:
        runtime_role = conn.execute(
            "select exists (select 1 from pg_roles where rolname = %s)",
            ("keptcash_tenant",),
        ).fetchone()
        if runtime_role and runtime_role[0]:
            conn.execute("set local role keptcash_tenant")
        conn.execute(
            "select set_config('app.tenant_id', %s, true)",
            (str(tenant_id),),
        )
        yield conn
