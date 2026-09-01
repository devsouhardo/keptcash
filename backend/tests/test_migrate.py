import os
from pathlib import Path

import psycopg
import pytest

from app.migrate import run

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")
MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"

# Tables created by the baseline migration plus every non-baseline migration
# that adds a table (currently: 0004_jobs.sql's `jobs`).
BASELINE_TABLE_COUNT = 25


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


def _reset_schema() -> None:
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        conn.execute("drop schema public cascade")
        conn.execute("create schema public")


def _table_names(conn: psycopg.Connection) -> set[str]:
    rows = conn.execute(
        "select table_name from information_schema.tables where table_schema = 'public'"
    ).fetchall()
    return {r[0] for r in rows}


@pytest.fixture(autouse=True)
def clean_db():
    _reset_schema()
    yield
    _reset_schema()


def test_fresh_db_creates_all_baseline_tables_and_migrations_table():
    applied = run(DATABASE_URL)

    # Assert containment, not equality: real migration files accumulate as
    # later issues land, and this test only cares that baseline applied.
    assert "0001_baseline" in applied
    with psycopg.connect(DATABASE_URL) as conn:
        tables = _table_names(conn)
        assert "schema_migrations" in tables
        assert len(tables - {"schema_migrations"}) == BASELINE_TABLE_COUNT


def test_running_twice_is_a_noop():
    run(DATABASE_URL)

    second = run(DATABASE_URL)

    assert second == []


def test_second_migration_file_applies_after_first():
    run(DATABASE_URL)
    extra = MIGRATIONS_DIR / "0002_test_marker.sql"
    extra.write_text("create table zzz_test_marker (id int primary key);")
    try:
        applied = run(DATABASE_URL)

        assert applied == ["0002_test_marker"]
        with psycopg.connect(DATABASE_URL) as conn:
            assert "zzz_test_marker" in _table_names(conn)
    finally:
        extra.unlink()


def test_marks_baseline_applied_when_tables_exist_but_untracked():
    # Simulates the initdb case: fresh volume applied docs/schema.sql via
    # Docker's initdb mount before schema_migrations existed at all.
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        baseline_sql = (MIGRATIONS_DIR / "0001_baseline.sql").read_text()
        conn.execute(baseline_sql)

    applied = run(DATABASE_URL)

    # Baseline itself is marked, not (re-)applied via a migration file; later
    # real migration files, if any, still run normally.
    assert "0001_baseline" not in applied
    with psycopg.connect(DATABASE_URL) as conn:
        rows = conn.execute("select name from schema_migrations").fetchall()
        assert "0001_baseline" in [r[0] for r in rows]
