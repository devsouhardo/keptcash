"""Document text extraction + ingestion (#61, part 2 of #33).

`documents.content` is what pgai embeds, so every accepted attachment lands
here as plain text. Allowed formats: PDF, DOCX, XLSX, CSV, plain text — gated
by extension AND magic bytes, capped at 10MB. A rejected file never becomes a
`documents` row; the case gets an audited `document_rejected` note instead.

A file that passes the gate but yields no text (a scanned-image PDF) is stored
with `content = EXTRACTION_EMPTY`. `documents` has no metadata column, so the
marker is a content sentinel; OCR is the deferred upgrade that replaces it.

Extracted text is untrusted data (golden rule 6): it is stored and classified
by keyword, never interpreted. No LLM call happens here.
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

import docx
import openpyxl
import psycopg
from pypdf import PdfReader

from .audit import audit

MAX_BYTES = 10 * 1024 * 1024
EXTRACTION_EMPTY = "[extraction=empty]"

# ponytail: type+size gate; ClamAV scan is the upgrade path
_MAGIC: dict[str, bytes | None] = {
    ".pdf": b"%PDF",
    ".docx": b"PK\x03\x04",
    ".xlsx": b"PK\x03\x04",
    ".csv": None,  # text formats: must decode as UTF-8 with no NUL bytes
    ".txt": None,
}

# "PO-1001" / "PO#1001" verbatim, or the reference after "P.O. number:" / "PO no." / "PO #".
_PO_NUMBER = re.compile(
    r"\b(PO[-#]?\d[A-Z0-9-]*)|\bP\.?O\.?\s*(?:number|no\.?|#)?\s*:?\s*([A-Z]*\d[A-Z0-9-]*)", re.I
)


class DocumentRejected(ValueError):
    """The file failed the type/size gate or its parser could not read it."""


def _decode_text(blob: bytes) -> str:
    if b"\x00" in blob:
        raise DocumentRejected("bad magic: binary content in a text file")
    try:
        return blob.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DocumentRejected("bad magic: text file is not UTF-8") from exc


def _pdf(blob: bytes) -> str:
    return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(blob)).pages)


def _docx(blob: bytes) -> str:
    return "\n".join(p.text for p in docx.Document(io.BytesIO(blob)).paragraphs)


def _xlsx(blob: bytes) -> str:
    workbook = openpyxl.load_workbook(io.BytesIO(blob), read_only=True, data_only=True)
    lines = []
    for sheet in workbook.worksheets:
        for row in sheet.iter_rows(values_only=True):
            cells = [str(cell) for cell in row if cell is not None]
            if cells:
                lines.append("\t".join(cells))
    return "\n".join(lines)


def _csv(blob: bytes) -> str:
    return "\n".join("\t".join(row) for row in csv.reader(io.StringIO(_decode_text(blob))))


_PARSERS = {".pdf": _pdf, ".docx": _docx, ".xlsx": _xlsx, ".csv": _csv, ".txt": _decode_text}


def extract_text(filename: str, blob: bytes) -> str:
    """Plain text of ``blob``; raises DocumentRejected when the gate or parser refuses it."""

    ext = PurePosixPath(filename).suffix.lower()
    if ext not in _MAGIC:
        raise DocumentRejected(f"type not allowed: {ext or 'no extension'}")
    if len(blob) > MAX_BYTES:
        raise DocumentRejected(f"size {len(blob)} exceeds {MAX_BYTES} bytes")
    magic = _MAGIC[ext]
    if magic is not None and not blob.startswith(magic):
        raise DocumentRejected(f"bad magic for {ext}")
    try:
        return _PARSERS[ext](blob).strip()
    except DocumentRejected:
        raise
    except Exception as exc:  # parser on untrusted bytes: any failure is a rejection
        raise DocumentRejected(f"unreadable {ext}: {type(exc).__name__}") from exc


def classify(filename: str, text: str) -> str:
    """`documents.doc_type`: contract | po | other."""

    # ponytail: keyword heuristic; LLM EXTRACT task is the upgrade path
    head = f"{filename}\n{text[:2000]}".lower()
    if "purchase order" in head or re.search(r"\bp\.?o\b", head):
        return "po"
    if any(word in head for word in ("agreement", "contract", "terms")):
        return "contract"
    return "other"


def ingest_attachment(
    conn: psycopg.Connection[Any],
    tenant_id: UUID,
    customer_id: UUID,
    case_id: UUID,
    filename: str,
    blob: bytes,
    *,
    document_id: UUID | None = None,
) -> UUID | None:
    """Extract, store and classify one attachment; returns the document id or None if rejected.

    Pass ``document_id`` to convert an existing placeholder row in place (the
    backfill path). A rejected placeholder is deleted so no row without real
    content survives.
    """

    try:
        text = extract_text(filename, blob)
    except DocumentRejected as exc:
        if document_id is not None:
            conn.execute(
                "delete from documents where tenant_id = %s and id = %s", (tenant_id, document_id)
            )
        audit(
            conn,
            "system",
            None,
            "document_rejected",
            "collection_case",
            case_id,
            after={"filename": filename, "reason": str(exc)},
        )
        return None

    content = text or EXTRACTION_EMPTY
    doc_type = classify(filename, text)
    if document_id is None:
        row = conn.execute(
            """
            insert into documents (tenant_id, customer_id, case_id, source, doc_type, filename,
                                   content)
            values (%s, %s, %s, 'email_attachment', %s, %s, %s)
            returning id
            """,
            (tenant_id, customer_id, case_id, doc_type, filename, content),
        ).fetchone()
        assert row is not None
        document_id = row[0]
    else:
        conn.execute(
            "update documents set doc_type = %s, content = %s where tenant_id = %s and id = %s",
            (doc_type, content, tenant_id, document_id),
        )

    if doc_type == "contract":
        conn.execute(
            "insert into contracts (tenant_id, customer_id, document_id) values (%s, %s, %s)",
            (tenant_id, customer_id, document_id),
        )
    elif doc_type == "po":
        match = _PO_NUMBER.search(text)
        # ponytail: po_number is NOT NULL; no regex hit means no structured row (never invent one)
        if match:
            po_number = (match.group(1) or match.group(2)).upper()
            # Link the invoice whose QBO po_reference names the same PO, ignoring
            # a "PO" prefix and punctuation ("PO-1001" == "po 1001" == "1001").
            invoice = conn.execute(
                "select id from invoices where tenant_id = %s and customer_id = %s"
                " and regexp_replace(upper(po_reference), '^PO|[^A-Z0-9]', '', 'g') = %s"
                " order by issued_date desc limit 1",
                (tenant_id, customer_id, re.sub(r"^PO|[^A-Z0-9]", "", po_number)),
            ).fetchone()
            conn.execute(
                """
                insert into purchase_orders (tenant_id, customer_id, invoice_id, document_id,
                                             po_number)
                values (%s, %s, %s, %s, %s)
                """,
                (tenant_id, customer_id, invoice[0] if invoice else None, document_id, po_number),
            )
    return document_id
