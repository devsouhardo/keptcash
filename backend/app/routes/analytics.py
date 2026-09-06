"""GET /analytics (#32): the numbers behind the one number.

Everything here is tenant-scoped SQL over stored rows plus the pure functions
in `metrics.py`; nothing is re-attributed on read (the per-case
`recovered_cents` was fixed at close, see `engine.matching`).

- recovered_cents / recovery_rate: stored per-case sum / invoiced value of
  every case the AI worked (an invoice with a collection case).
- recovered_weekly: that sum bucketed by the calendar week the case closed.
- dso_trend: `metrics.dso_trend` over invoices + their matched payments.
- cases_by_state: a count for every §10 state, zeros included.
- edit_rate: share of sent AI drafts that went out verbatim
  (`sent_body = draft_body`) — the autonomy signal (§2.2).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends

from ..auth import CurrentUser, current_user
from ..engine.state import TRANSITIONS
from ..metrics import InvoiceRow, PaymentRow, dso_trend, ratio, week_starts
from ..tenancy import tenant_connection

router = APIRouter()

CASE_STATES: tuple[str, ...] = tuple(
    dict.fromkeys([*(s for s, _ in TRANSITIONS), *TRANSITIONS.values()])
)


@router.get("/analytics")
def analytics(user: CurrentUser = Depends(current_user)) -> dict[str, object]:  # noqa: B008
    """Recovered over time, recovery rate, DSO trend, cases by state, edit rate."""

    as_of = datetime.now(UTC).date()
    tenant_id = user.tenant_id
    with tenant_connection(tenant_id) as conn:
        recovered, worked = conn.execute(
            """
            select coalesce(sum(cc.recovered_cents), 0), coalesce(sum(i.amount_cents), 0)
            from collection_cases cc
            join invoices i on i.id = cc.invoice_id and i.tenant_id = cc.tenant_id
            where cc.tenant_id = %s
            """,
            (tenant_id,),
        ).fetchone() or (0, 0)
        weekly_rows = conn.execute(
            """
            select date_trunc('week', closed_at)::date, sum(recovered_cents)
            from collection_cases
            where tenant_id = %s and recovered_cents > 0
            group by 1
            """,
            (tenant_id,),
        ).fetchall()
        state_rows = conn.execute(
            "select state, count(*) from collection_cases where tenant_id = %s group by state",
            (tenant_id,),
        ).fetchall()
        verbatim, sent = conn.execute(
            """
            select count(*) filter (where sent_body = draft_body), count(*)
            from communications
            where tenant_id = %s and direction = 'outbound'
              and draft_body is not null and sent_body is not null
            """,
            (tenant_id,),
        ).fetchone() or (0, 0)
        invoice_rows = conn.execute(
            """
            select id, amount_cents, balance_cents, issued_date, due_date
            from invoices where tenant_id = %s
            """,
            (tenant_id,),
        ).fetchall()
        payment_rows = conn.execute(
            """
            select matched_invoice_id, amount_cents, received_date
            from payments where tenant_id = %s and matched_invoice_id is not null
            """,
            (tenant_id,),
        ).fetchall()

    payments_by_invoice: dict[UUID, list[PaymentRow]] = defaultdict(list)
    for invoice_id, amount_cents, received_date in payment_rows:
        payments_by_invoice[invoice_id].append(PaymentRow(amount_cents, received_date))
    history = [
        (InvoiceRow(amount, balance, issued, due), payments_by_invoice[invoice_id])
        for invoice_id, amount, balance, issued, due in invoice_rows
    ]
    weekly = {week: 0 for week in week_starts(as_of)}
    for week, cents in weekly_rows:
        if week in weekly:
            weekly[week] = int(cents)
    by_state = dict.fromkeys(CASE_STATES, 0) | {state: int(n) for state, n in state_rows}

    return {
        "recovered_cents": int(recovered),
        "recovery_rate": ratio(int(recovered), int(worked)),
        "recovered_weekly": [
            {"week_start": week.isoformat(), "recovered_cents": cents}
            for week, cents in weekly.items()
        ],
        "dso_trend": dso_trend(history, as_of=as_of),
        "cases_by_state": by_state,
        "edit_rate": ratio(int(verbatim), int(sent)),
        "as_of": as_of.isoformat(),
    }
