"""Case opener (planning pack §6.5): overdue invoices become collection cases.

Recurring `open_cases` job, one per tenant. For every invoice that still
carries a balance, is at least `min_days_overdue` past due and has no case,
it inserts a NEW case, audits it, queues `diagnose_case` and moves the case
to DIAGNOSING through `transition()`. `collection_cases.invoice_id` is
unique, so a second run is a no-op for invoices already opened.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from ..audit import audit
from ..queue import Job, enqueue
from .state import SYSTEM, Event, transition

# Invoices settle in transit: a payment posted on the due date can take a few
# days to reach QBO, so opening on day one would chase money already sent.
# Tenants override via `tenants.settings.min_days_overdue`.
DEFAULT_MIN_DAYS_OVERDUE = 3


def _min_days_overdue(conn: psycopg.Connection[Any], tenant_id: UUID) -> int:
    row = conn.execute("select settings from tenants where id = %s", (tenant_id,)).fetchone()
    value = (row[0] if row else {}).get("min_days_overdue", DEFAULT_MIN_DAYS_OVERDUE)
    return int(value)


def open_cases(conn: psycopg.Connection[Any], job: Job) -> None:
    tenant_id = job.tenant_id
    today = datetime.now(UTC).date()
    cutoff = today - timedelta(days=_min_days_overdue(conn, tenant_id))

    # Dirty-data guard: a customer already disputing one invoice should not
    # get a fresh chase on another; a human owns that relationship for now.
    rows = conn.execute(
        """
        select i.id,
               exists (
                 select 1
                 from disputes d
                 join collection_cases dc on dc.id = d.case_id
                 join invoices di on di.id = dc.invoice_id
                 where d.tenant_id = i.tenant_id
                   and di.customer_id = i.customer_id
                   and d.resolution is null
               ) as customer_disputing
        from invoices i
        where i.tenant_id = %s
          and i.balance_cents > 0
          and i.due_date <= %s
          and not exists (select 1 from collection_cases c where c.invoice_id = i.id)
        order by i.due_date, i.id
        """,
        (tenant_id, cutoff),
    ).fetchall()

    skipped: list[dict[str, str]] = []
    for invoice_id, customer_disputing in rows:
        if customer_disputing:
            skipped.append(
                {"invoice_id": str(invoice_id), "reason": "customer has an open dispute"}
            )
            continue
        case_row = conn.execute(
            "insert into collection_cases (tenant_id, invoice_id) values (%s, %s) returning id",
            (tenant_id, invoice_id),
        ).fetchone()
        assert case_row is not None
        case_id: UUID = case_row[0]
        audit(
            conn,
            "system",
            None,
            "case_opened",
            "collection_case",
            case_id,
            after={"state": "NEW", "invoice_id": str(invoice_id)},
        )
        enqueue(conn, "diagnose_case", {"case_id": str(case_id)}, tenant_id)
        transition(conn, case_id, Event.DIAGNOSED, actor=SYSTEM)

    if skipped:
        conn.execute(
            """
            update integrations
            set sync_health = sync_health || %s::jsonb
            where tenant_id = %s and provider = 'qbo'
            """,
            (Jsonb({"open_cases_skipped": skipped}), tenant_id),
        )
