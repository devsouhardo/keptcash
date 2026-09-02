"""Point the whole suite at a dedicated test database.

`test_migrate.py` drops and recreates the `public` schema around every test.
Left on the default `DATABASE_URL`, that ran against the same database
`scripts/dev-local.sh up` serves, so a routine `uv run pytest` destroyed seeded
dev users, synced QBO rows and the encrypted OAuth tokens in `integrations` —
the last of which costs a human round trip through Intuit's consent screen to
restore. See signals/pytest-drops-dev-database.md.

Every test module reads `DATABASE_URL` at import time and the app's connection
helpers read it at call time, so redirecting the environment variable here —
before any test module is imported — covers both.
"""

from __future__ import annotations

import os
from urllib.parse import urlparse, urlunparse

import psycopg

DEV_DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")


def _dbname(url: str) -> str:
    return urlparse(url).path.lstrip("/")


def _with_dbname(url: str, name: str) -> str:
    return urlunparse(urlparse(url)._replace(path=f"/{name}"))


def _test_database_url() -> str:
    """The dedicated test database, defaulting to '<dev db>_test'."""
    explicit = os.environ.get("TEST_DATABASE_URL")
    if explicit:
        if _dbname(explicit) == _dbname(DEV_DATABASE_URL):
            raise RuntimeError(
                f"TEST_DATABASE_URL names {_dbname(explicit)!r}, the same database as "
                "DATABASE_URL. The suite drops the public schema; refusing to run."
            )
        return explicit
    return _with_dbname(DEV_DATABASE_URL, f"{_dbname(DEV_DATABASE_URL)}_test")


def _ensure_database(url: str) -> None:
    """Create the test database if it does not exist yet (no-op when it does)."""
    name = _dbname(url)
    maintenance = _with_dbname(url, "postgres")
    try:
        with psycopg.connect(maintenance, connect_timeout=2, autocommit=True) as conn:
            exists = conn.execute(
                "select 1 from pg_database where datname = %s", (name,)
            ).fetchone()
            if not exists:
                # Identifier can't be parameterised; it is derived from our own
                # DATABASE_URL, not from user input.
                conn.execute(f'create database "{name}"')
    except psycopg.Error:
        # Unreachable Postgres is handled by each module's skipif guard.
        pass


TEST_DATABASE_URL = _test_database_url()
_ensure_database(TEST_DATABASE_URL)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL


import pytest  # noqa: E402

from app.migrate import run  # noqa: E402


def _reachable(url: str) -> bool:
    try:
        with psycopg.connect(url, connect_timeout=2) as conn:
            conn.execute("select 1")
        return True
    except psycopg.Error:
        return False


def _schema_present(url: str) -> bool:
    try:
        with psycopg.connect(url, connect_timeout=2) as conn:
            row = conn.execute("select to_regclass('public.tenants')").fetchone()
        return bool(row and row[0])
    except psycopg.Error:
        return False


@pytest.fixture(autouse=True)
def _migrated_test_schema() -> None:
    """Keep the test database migrated.

    `test_migrate.py` drops the `public` schema around each of its tests and
    leaves it empty, so whichever module runs next would otherwise find no
    tables. Re-applying migrations when they are missing makes module order
    irrelevant.
    """
    if not _reachable(TEST_DATABASE_URL):
        # No Postgres (CI's backend job has none) — each module's own skipif
        # guard handles it; migrating here would raise instead of skipping.
        return
    if not _schema_present(TEST_DATABASE_URL):
        run(TEST_DATABASE_URL)
