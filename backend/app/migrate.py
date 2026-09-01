"""Ordered SQL migration runner. No Alembic, no ORM: each file in
backend/migrations/ is applied once, in filename order, inside its own
transaction; applied names are recorded in schema_migrations.

Run as: uv run python -m app.migrate
"""

import os
import sys
from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"

CREATE_MIGRATIONS_TABLE = """
create table if not exists schema_migrations (
    name text primary key,
    applied_at timestamptz not null default now()
);
"""

# First baseline migration + a table it creates, used to detect the case
# where a fresh volume already got docs/schema.sql via Docker's initdb
# mount, before schema_migrations existed to track anything.
BASELINE_NAME = "0001_baseline"
BASELINE_SENTINEL_TABLE = "tenants"


def migration_files() -> list[Path]:
    return sorted(MIGRATIONS_DIR.glob("*.sql"))


def _table_exists(conn: psycopg.Connection, name: str) -> bool:
    row = conn.execute(
        """
        select exists (
            select 1 from information_schema.tables
            where table_schema = 'public' and table_name = %s
        )
        """,
        (name,),
    ).fetchone()
    return bool(row and row[0])


def _applied_names(conn: psycopg.Connection) -> set[str]:
    rows = conn.execute("select name from schema_migrations").fetchall()
    return {row[0] for row in rows}


def _mark_applied(conn: psycopg.Connection, name: str) -> None:
    conn.execute("insert into schema_migrations (name) values (%s)", (name,))


def run(database_url: str) -> list[str]:
    """Applies pending migrations in order. Returns the names newly applied."""
    newly_applied: list[str] = []
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(CREATE_MIGRATIONS_TABLE)
        applied = _applied_names(conn)

        files = migration_files()
        if files and files[0].stem == BASELINE_NAME and BASELINE_NAME not in applied:
            if _table_exists(conn, BASELINE_SENTINEL_TABLE):
                _mark_applied(conn, BASELINE_NAME)
                applied.add(BASELINE_NAME)
                print(f"schema_migrations: marked {BASELINE_NAME} applied (pre-existing schema)")

        for path in files:
            name = path.stem
            if name in applied:
                continue
            with conn.transaction():
                conn.execute(path.read_text())
                _mark_applied(conn, name)
            newly_applied.append(name)
            print(f"applied {path.name}")

    return newly_applied


def main() -> None:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        print("DATABASE_URL is not set", file=sys.stderr)
        raise SystemExit(1)
    applied = run(database_url)
    if not applied:
        print("no pending migrations")


if __name__ == "__main__":
    main()
