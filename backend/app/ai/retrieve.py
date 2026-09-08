"""Hybrid retrieval over `document_chunks` (#62; planning pack §RAG).

`search_documents` ranks chunks by 0.6 x cosine similarity + 0.4 x `ts_rank`,
scoped by `tenant_id` in the WHERE clause (never filtered in Python) and
optionally narrowed to one customer. Every hit carries its `document_id`, so
every fact retrieved cites a source row.

The query is embedded here rather than in SQL: #60 vendored pgai's SQL, not
the extension, so `ai.embed()` does not exist in our databases. One `httpx`
POST to the Gemini embedding endpoint, same model and dimensions the
vectorizer uses (0014_gemini_embeddings.sql), and the vector travels in as a
bound parameter. Same `GEMINI_API_KEY` as the LLM: one Google key, no OpenAI.

`retrieve_evidence` is the engine's entry point: it returns `[]` (and logs)
when `GEMINI_API_KEY` is unset or the embedding call fails, so diagnosis and
disputes keep working without retrieval.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
import psycopg

logger = logging.getLogger(__name__)

EMBED_MODEL = "gemini-embedding-001"  # must match 0014_gemini_embeddings.sql
EMBED_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{EMBED_MODEL}:embedContent"
DIMS = 1536  # gemini-embedding-001 supports outputDimensionality; keeps vector(1536)
NOTE_CHARS = 120  # how much of a chunk an evidence ref quotes

_SEARCH_SQL = """
select c.chunk, c.document_id,
       1 - (c.embedding <=> %(vector)s::vector)                          as vec_score,
       ts_rank(c.chunk_tsv, plainto_tsquery('english', %(query)s))       as kw_score
from document_chunks c
where c.tenant_id = %(tenant_id)s
  and (%(customer_id)s::uuid is null or c.document_id in
       (select id from documents where customer_id = %(customer_id)s::uuid))
order by (0.6 * (1 - (c.embedding <=> %(vector)s::vector))
        + 0.4 * ts_rank(c.chunk_tsv, plainto_tsquery('english', %(query)s))) desc
limit %(k)s
"""


class EmbedError(Exception):
    """The embedding call failed or returned something that is not a vector."""


@dataclass(frozen=True)
class Chunk:
    chunk: str
    document_id: UUID
    vec_score: float
    kw_score: float

    def evidence_ref(self) -> dict[str, str]:
        return {
            "entity": "document",
            "id": str(self.document_id),
            "field": "content",
            "note": self.chunk[:NOTE_CHARS],
        }


def _client() -> httpx.Client:
    return httpx.Client(timeout=30)  # tests swap in a MockTransport here


def embed_query(text: str) -> list[float]:
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise EmbedError("GEMINI_API_KEY not set")
    try:
        with _client() as client:
            response = client.post(
                EMBED_URL,
                headers={"x-goog-api-key": key},
                json={"content": {"parts": [{"text": text}]}, "outputDimensionality": DIMS},
            )
            response.raise_for_status()
            vector = response.json()["embedding"]["values"]
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise EmbedError(f"{type(exc).__name__}: {exc}") from exc
    if not isinstance(vector, list) or len(vector) != DIMS:
        raise EmbedError(f"expected a {DIMS}-dim vector")
    return [float(x) for x in vector]


def search_documents(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    query: str,
    customer_id: UUID | None = None,
    k: int = 12,
) -> list[Chunk]:
    """Top-k chunks for `tenant_id` by hybrid score. Raises `EmbedError`."""
    has_chunks = conn.execute(
        """
        select exists (
          select 1 from document_chunks c
          where c.tenant_id = %(tenant_id)s
            and (%(customer_id)s::uuid is null or c.document_id in
                 (select id from documents where customer_id = %(customer_id)s::uuid)))
        """,
        {"tenant_id": tenant_id, "customer_id": customer_id},
    ).fetchone()
    if not (has_chunks and has_chunks[0]):
        return []  # nothing to rank; skip the paid embedding call
    vector = embed_query(query)
    rows = conn.execute(
        _SEARCH_SQL,
        {
            "tenant_id": tenant_id,
            "customer_id": customer_id,
            "query": query,
            "vector": "[" + ",".join(repr(x) for x in vector) + "]",
            "k": k,
        },
    ).fetchall()
    return [
        Chunk(chunk, document_id, float(vec), float(kw)) for chunk, document_id, vec, kw in rows
    ]


def case_query(conn: psycopg.Connection[Any], case_id: UUID) -> str:
    """The retrieval query for a case, from ledger rows only: customer + invoice number."""
    row = conn.execute(
        """
        select c.name, i.number from collection_cases cc
        join invoices i on i.id = cc.invoice_id
        join customers c on c.id = i.customer_id
        where cc.id = %s
        """,
        (case_id,),
    ).fetchone()
    if row is None:
        raise LookupError(f"collection case {case_id} not found")
    return f"{row[0]} invoice {row[1]}"


def retrieve_evidence(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    query: str,
    customer_id: UUID | None = None,
    k: int = 12,
) -> list[Chunk]:
    """`search_documents` for the engine: never raises, drops any chunk whose
    document does not resolve within the tenant (the FK + scope trigger make
    that impossible today; the check is what the evidence contract promises)."""
    try:
        chunks = search_documents(conn, tenant_id, query, customer_id, k)
    except EmbedError as exc:
        logger.warning("retrieval skipped for tenant %s: %s", tenant_id, exc)
        return []
    if not chunks:
        return []
    resolvable = {
        row[0]
        for row in conn.execute(
            "select id from documents where tenant_id = %s and id = any(%s)",
            (tenant_id, [c.document_id for c in chunks]),
        )
    }
    return [c for c in chunks if c.document_id in resolvable]
