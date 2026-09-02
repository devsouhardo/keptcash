"""The suite must never run against — or destroy — the local dev database.

`test_migrate.py` drops and recreates the `public` schema around every test.
Before conftest.py redirected it, that ran against the same database
`scripts/dev-local.sh up` serves, so any full `uv run pytest` wiped seeded dev
users, synced QBO rows and the encrypted OAuth tokens in `integrations`.
See signals/pytest-drops-dev-database.md.
"""

from __future__ import annotations

import os

from tests.conftest import DEV_DATABASE_URL, _dbname


def test_tests_do_not_target_the_dev_database() -> None:
    active = os.environ["DATABASE_URL"]
    assert active != DEV_DATABASE_URL, (
        "tests are pointed at the dev database; test_migrate.py would drop its schema"
    )
    assert _dbname(active) != _dbname(DEV_DATABASE_URL), (
        f"test database name {_dbname(active)!r} collides with the dev database"
    )


def test_dev_database_still_has_its_own_schema() -> None:
    """The dev db must survive a full test run; skips if it isn't up."""
    import psycopg

    try:
        with psycopg.connect(DEV_DATABASE_URL, connect_timeout=2) as conn:
            row = conn.execute(
                "select count(*) from information_schema.tables where table_schema='public'"
            ).fetchone()
    except psycopg.Error:
        import pytest

        pytest.skip("dev database not running")
    assert row is not None
