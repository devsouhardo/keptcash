import os

import psycopg


def db_ok() -> bool:
    """True when DATABASE_URL points at a reachable Postgres.

    Health checks are deliberately unscoped: they verify database liveness,
    not access to any tenant's data.
    """
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        return False
    try:
        with psycopg.connect(url, connect_timeout=2, autocommit=True) as conn:
            conn.execute("select 1")
        return True
    except psycopg.Error:
        return False
