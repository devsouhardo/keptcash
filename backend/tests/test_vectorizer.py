"""Integration: a `documents` row is chunked + embedded into `document_chunks`
by the pgai vectorizer (backend/migrations/0012_pgai.sql), with no app code
in the loop.

Real Gemini call. Skips loudly without GEMINI_API_KEY (doppler has it, CI does
not) or docker (the vectorizer worker runs once from its image against the
test database, so the compose worker pointed at the dev db is not involved).
"""

import os
import shutil
import subprocess
import time
from urllib.parse import urlparse, urlunparse
from uuid import uuid4

import psycopg
import pytest

from app.migrate import run
from app.tenancy import admin_connection, tenant_connection

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")
WORKER_IMAGE = os.environ.get("PGAI_WORKER_IMAGE", "timescale/pgai-vectorizer-worker:v0.12.1")

CONTENT = (
    "Master services agreement between Acme Corp and Keptcash Pilot Ltd. "
    "Payment terms: net 30 from invoice date. Late payments accrue interest at 1.5% per month. "
    "Disputes must be raised in writing within 10 business days of the invoice date. "
) * 12  # ~2.5k chars: forces more than one 800-char chunk


def _db_reachable() -> bool:
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=2) as conn:
            conn.execute("select 1")
        return True
    except psycopg.Error:
        return False


pytestmark = [
    pytest.mark.skipif(
        not os.environ.get("GEMINI_API_KEY"),
        reason="GEMINI_API_KEY not set (doppler run -- ...); pgai embeds via Gemini",
    ),
    pytest.mark.skipif(shutil.which("docker") is None, reason="docker not on PATH"),
    pytest.mark.skipif(
        not _db_reachable(),
        reason=f"DATABASE_URL ({DATABASE_URL}) is unreachable; start it: scripts/dev-local.sh up",
    ),
]


def _worker_db_url() -> str:
    """The test db as seen from inside the worker container."""
    parts = urlparse(DATABASE_URL)
    host = parts.hostname or "localhost"
    if host in ("localhost", "127.0.0.1"):
        netloc = parts.netloc.replace(host, "host.docker.internal")
        parts = parts._replace(netloc=netloc)
    return urlunparse(parts)


def _run_worker_once() -> None:
    cmd = [
        "docker", "run", "--rm",
        "--add-host", "host.docker.internal:host-gateway",
        "-e", "GEMINI_API_KEY",
        WORKER_IMAGE,
        "--db-url", _worker_db_url(),
        "--once",
    ]  # fmt: skip
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, f"worker failed:\n{proc.stdout}\n{proc.stderr}"


@pytest.fixture
def document() -> tuple[str, str]:
    run(DATABASE_URL)
    tenant_id, doc_id = str(uuid4()), str(uuid4())
    with admin_connection() as conn:
        conn.execute("insert into tenants (id, name) values (%s, %s)", (tenant_id, "Vectorizer"))
    # Inserted the way the app will: tenant-scoped role, RLS on.
    with tenant_connection(tenant_id) as conn:
        conn.execute(
            """
            insert into documents (id, tenant_id, source, doc_type, filename, content)
            values (%s, %s, 'upload', 'contract', 'msa.txt', %s)
            """,
            (doc_id, tenant_id, CONTENT),
        )
    yield tenant_id, doc_id
    with admin_connection() as conn:
        conn.execute("delete from documents where id = %s", (doc_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


def _chunks(tenant_id: str, doc_id: str) -> list[tuple[int, str, int]]:
    with tenant_connection(tenant_id) as conn:
        return conn.execute(
            """
            select chunk_seq, chunk, vector_dims(embedding)
            from document_chunks where document_id = %s order by chunk_seq
            """,
            (doc_id,),
        ).fetchall()


def test_document_insert_is_chunked_and_embedded(document: tuple[str, str]) -> None:
    tenant_id, doc_id = document

    _run_worker_once()
    deadline = time.monotonic() + 30
    rows = _chunks(tenant_id, doc_id)
    while not rows and time.monotonic() < deadline:
        time.sleep(1)
        rows = _chunks(tenant_id, doc_id)

    assert len(rows) > 1, "expected several 800-char chunks"
    assert [r[0] for r in rows] == list(range(len(rows)))
    assert all(r[2] == 1536 for r in rows)
    assert all(r[1] and r[1] in CONTENT for r in rows)

    with admin_connection() as conn:
        scoped = conn.execute(
            "select count(*) from document_chunks where document_id = %s and tenant_id = %s",
            (doc_id, tenant_id),
        ).fetchone()
    assert scoped == (len(rows),)
    # Another tenant sees nothing (RLS on document_chunks).
    assert _chunks(str(uuid4()), doc_id) == []


def test_document_delete_removes_its_chunks(document: tuple[str, str]) -> None:
    tenant_id, doc_id = document
    _run_worker_once()
    assert _chunks(tenant_id, doc_id)

    with tenant_connection(tenant_id) as conn:
        conn.execute("delete from documents where id = %s", (doc_id,))

    assert _chunks(tenant_id, doc_id) == []
