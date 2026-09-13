from datetime import UTC, date, datetime

import psycopg
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from .audit import router as audit_router
from .auth import CurrentUser, current_user
from .connectors.gmail import router as gmail_router
from .connectors.nylas import router as nylas_router
from .connectors.qbo import router as qbo_router
from .db import db_ok
from .metrics import DSO_PERIOD_DAYS, InvoiceRow, dashboard_metrics, ratio
from .notifications import router as notifications_router
from .routes.agent_runs import router as agent_runs_router
from .routes.analytics import router as analytics_router
from .routes.cases import router as cases_router
from .routes.communications import router as communications_router
from .routes.customers import router as customers_router
from .routes.disputes import router as disputes_router
from .routes.invoices import router as invoices_router
from .routes.payments import router as payments_router
from .tenancy import tenant_connection
from .webhooks import router as webhook_router

app = FastAPI(title="Keptcash API")
app.include_router(audit_router)
app.include_router(qbo_router)
app.include_router(gmail_router)
app.include_router(nylas_router)
app.include_router(webhook_router)
app.include_router(invoices_router)
app.include_router(customers_router)
app.include_router(cases_router)
app.include_router(communications_router)
app.include_router(disputes_router)
app.include_router(payments_router)
app.include_router(analytics_router)
app.include_router(agent_runs_router)
app.include_router(notifications_router)


@app.exception_handler(psycopg.DataError)
def bad_input(_: Request, exc: psycopg.DataError) -> JSONResponse:
    """psycopg rejects some inputs client-side (a NUL byte in text, an out-of-range int)
    before any SQL runs; that is the caller's bad input, not a server fault."""
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.get("/healthz")
def healthz() -> dict:
    """Liveness + db reachability. e2e asserts db == 'up' against the real stack."""
    return {"ok": True, "db": "up" if db_ok() else "down"}


@app.get("/me")
def me(user: CurrentUser = Depends(current_user)) -> dict[str, str]:  # noqa: B008
    """Return the verified identity for the dashboard's request context."""

    return {
        "tenant_id": str(user.tenant_id),
        "user_id": str(user.id),
        "clerk_user_id": user.clerk_user_id,
        "email": user.email,
        "clerk_role": user.clerk_role,
    }


@app.get("/dashboard")
def dashboard(user: CurrentUser = Depends(current_user)) -> dict:  # noqa: B008
    """Totals, aging buckets, $ recovered and DSO for the caller's tenant.

    Readable by any authenticated role. All arithmetic lives in `metrics.py`;
    this route only fetches rows and composes.
    """

    as_of = datetime.now(UTC).date()
    # The math needs exactly two kinds of row: anything still outstanding, and
    # anything issued inside the DSO window. Filtering here keeps a long invoice
    # history out of the response path.
    earliest_issued = date.fromordinal(as_of.toordinal() - DSO_PERIOD_DAYS + 1)
    with tenant_connection(user.tenant_id) as conn:
        rows = conn.execute(
            """
            select amount_cents, balance_cents, issued_date, due_date
            from invoices
            where tenant_id = %s and (balance_cents > 0 or issued_date >= %s)
            """,
            (user.tenant_id, earliest_issued),
        ).fetchall()
        # Fixed per case at close by the attribution rule (engine/matching.py);
        # the dashboard only sums what was stored, never re-derives.
        recovered = conn.execute(
            "select coalesce(sum(recovered_cents), 0) from collection_cases where tenant_id = %s",
            (user.tenant_id,),
        ).fetchone()
        active_cases = conn.execute(
            "select count(*) from collection_cases where tenant_id = %s and state != 'CLOSED'",
            (user.tenant_id,),
        ).fetchone()
        drafts_awaiting_send = conn.execute(
            """
            select count(*) from collection_cases
            where tenant_id = %s and state = 'AWAITING_APPROVAL'
            """,
            (user.tenant_id,),
        ).fetchone()
        open_promises = conn.execute(
            "select count(*) from promises_to_pay where tenant_id = %s and status = 'open'",
            (user.tenant_id,),
        ).fetchone()
        # Same query shape as routes/analytics.py's recovery_rate — one
        # definition of "worked", never two.
        recovered_worked = conn.execute(
            """
            select coalesce(sum(cc.recovered_cents), 0), coalesce(sum(i.amount_cents), 0)
            from collection_cases cc
            join invoices i on i.id = cc.invoice_id and i.tenant_id = cc.tenant_id
            where cc.tenant_id = %s
            """,
            (user.tenant_id,),
        ).fetchone()

    invoices = [
        InvoiceRow(
            amount_cents=amount_cents,
            balance_cents=balance_cents,
            issued_date=issued_date,
            due_date=due_date,
        )
        for amount_cents, balance_cents, issued_date, due_date in rows
    ]
    recovered_sum, worked_sum = recovered_worked or (0, 0)
    return dashboard_metrics(
        invoices,
        [],
        as_of=as_of,
        recovered_cents=int(recovered[0]) if recovered else 0,
        active_cases=int(active_cases[0]) if active_cases else 0,
        open_promises=int(open_promises[0]) if open_promises else 0,
        drafts_awaiting_send=int(drafts_awaiting_send[0]) if drafts_awaiting_send else 0,
        recovery_rate=ratio(int(recovered_sum), int(worked_sum)),
    )
