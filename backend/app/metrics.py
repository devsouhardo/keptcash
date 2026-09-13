"""Deterministic dashboard money math.

Golden rule 3: nothing here goes near an LLM.  Every number the dashboard shows
is computed from database rows by the pure functions below, so a reviewer can
hand-check the arithmetic and a test can pin it exactly.

Golden rule 1: money is integer cents throughout.  Nothing is rounded to
dollars — the frontend formats for display.

Aging boundaries (planning pack §5).  Buckets partition the *overdue* balance,
so an invoice that is not yet due sits in ``current_cents`` and in no bucket:

    days overdue <= 0   current, unbucketed
    1  .. 30            "0-30"
    31 .. 60            "31-60"
    61 .. 90            "61-90"
    91 and beyond       "90+"

``sum(aging_buckets) == overdue_cents`` and
``current_cents + overdue_cents == total_ar_cents`` are invariants, both tested.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

BUCKET_LABELS: tuple[str, ...] = ("0-30", "31-60", "61-90", "90+")

# Trailing window for the DSO ratio, in days (planning pack §3 success metrics).
DSO_PERIOD_DAYS = 90


@dataclass(frozen=True)
class InvoiceRow:
    """The invoice columns the dashboard needs, already in integer cents."""

    amount_cents: int
    balance_cents: int
    issued_date: date
    due_date: date


@dataclass(frozen=True)
class PaymentRow:
    """The payment columns the dashboard needs, already in integer cents."""

    amount_cents: int
    received_date: date


def days_overdue(invoice: InvoiceRow, as_of: date) -> int:
    """Whole days past the due date; zero on the due date, negative before it."""

    return (as_of - invoice.due_date).days


def _is_outstanding(invoice: InvoiceRow) -> bool:
    """Only a positive balance is money still owed; credits are not AR."""

    return invoice.balance_cents > 0


def bucket_label(overdue: int) -> str | None:
    """Return the aging bucket for a day count, or None when not yet overdue.

    Public because it is the single definition of a bucket boundary in the
    codebase — `routes/invoices.py` classifies rows with it so the list screen
    and the dashboard can never disagree about what "31-60" means.
    """

    if overdue <= 0:
        return None
    if overdue <= 30:
        return "0-30"
    if overdue <= 60:
        return "31-60"
    if overdue <= 90:
        return "61-90"
    return "90+"


def aging_buckets(invoices: list[InvoiceRow], as_of: date) -> dict[str, int]:
    """Split outstanding overdue balances into the four §5 buckets."""

    buckets = dict.fromkeys(BUCKET_LABELS, 0)
    for invoice in invoices:
        if not _is_outstanding(invoice):
            continue
        label = bucket_label(days_overdue(invoice, as_of))
        if label is not None:
            buckets[label] += invoice.balance_cents
    return buckets


def total_ar_cents(invoices: list[InvoiceRow]) -> int:
    """Every outstanding balance, due or not."""

    return sum(i.balance_cents for i in invoices if _is_outstanding(i))


def current_cents(invoices: list[InvoiceRow], as_of: date) -> int:
    """Outstanding balances that are not yet past their due date."""

    return sum(
        i.balance_cents
        for i in invoices
        if _is_outstanding(i) and days_overdue(i, as_of) <= 0
    )


def overdue_cents(invoices: list[InvoiceRow], as_of: date) -> int:
    """Outstanding balances past their due date."""

    return sum(
        i.balance_cents
        for i in invoices
        if _is_outstanding(i) and days_overdue(i, as_of) > 0
    )


def credit_sales_cents(
    invoices: list[InvoiceRow], as_of: date, period_days: int = DSO_PERIOD_DAYS
) -> int:
    """Invoiced value in the trailing window — the denominator of the DSO ratio.

    The window is the ``period_days`` ending on ``as_of``, inclusive of both
    ends: an invoice issued exactly ``period_days`` ago counts, one issued a day
    earlier does not.
    """

    earliest = date.fromordinal(as_of.toordinal() - period_days + 1)
    return sum(
        i.amount_cents for i in invoices if earliest <= i.issued_date <= as_of
    )


def dso_days(
    invoices: list[InvoiceRow], as_of: date, period_days: int = DSO_PERIOD_DAYS
) -> float:
    """Days sales outstanding, the standard formula over a trailing window.

        DSO = total AR / credit sales in the period x days in the period

    Computed in ``Decimal`` so the result does not inherit binary-float drift,
    then rounded half-up to one decimal — enough resolution for the trend a CFO
    reads, without implying precision the inputs do not have.

    A tenant with no credit sales in the window returns ``0.0`` rather than
    dividing by zero.  That is the honest answer: DSO is undefined without
    sales, and the dashboard shows a zero rather than an error.
    """

    sales = credit_sales_cents(invoices, as_of, period_days)
    if sales <= 0:
        return 0.0
    ratio = (Decimal(total_ar_cents(invoices)) / Decimal(sales)) * Decimal(period_days)
    return float(ratio.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def recovered_cents(payments: list[PaymentRow]) -> int:
    """Payments alone are never "recovered": always 0.

    Attribution is per case, not per payment — summing payments would credit
    the AI for money that would have arrived anyway.  The real number is
    computed once at close by `engine.matching.attributed_recovery_cents`,
    stored in `collection_cases.recovered_cents`, and handed to
    `dashboard_metrics(recovered_cents=...)`.  This function survives only for
    the #10 contract (`tests/test_metrics.py`); drop both together.
    """

    return 0


def ratio(numerator: int, denominator: int) -> float:
    """``numerator / denominator`` rounded half-up to three places; 0.0 without a denominator.

    Recovery rate and edit rate are both plain shares, so they share one
    definition — and the same Decimal path `dso_days` uses, for the same reason.
    """

    if denominator <= 0:
        return 0.0
    share = Decimal(numerator) / Decimal(denominator)
    return float(share.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))


# Weekly points on the analytics trend lines.
TREND_WEEKS = 12


def week_starts(as_of: date, weeks: int = TREND_WEEKS) -> list[date]:
    """The Mondays of the ``weeks`` calendar weeks ending with the one containing ``as_of``."""

    this_week = as_of - timedelta(days=as_of.weekday())
    return [this_week - timedelta(weeks=k) for k in range(weeks - 1, -1, -1)]


def dso_trend(
    history: list[tuple[InvoiceRow, list[PaymentRow]]],
    *,
    as_of: date,
    weeks: int = TREND_WEEKS,
    period_days: int = DSO_PERIOD_DAYS,
) -> list[dict[str, Any]]:
    """DSO as of the end of each of the last ``weeks`` calendar weeks.

    Each invoice comes with the payments matched to it, so the balance at an
    earlier date is reconstructed by walking back from today's balance:
    ``balance_at(t) = balance_now + payments received after t``.  Invoices not
    yet issued at ``t`` do not exist at ``t``.  The last point is as of
    ``as_of`` itself and therefore equals the dashboard's ``dso_days``.

    # ponytail: credit notes are ignored on the walk back; add them when a
    # tenant with heavy credit-memo use asks why the trend and QBO disagree.
    """

    points: list[dict[str, Any]] = []
    for week_start in week_starts(as_of, weeks):
        at = min(week_start + timedelta(days=6), as_of)
        rows = [
            InvoiceRow(
                amount_cents=invoice.amount_cents,
                balance_cents=invoice.balance_cents
                + sum(p.amount_cents for p in payments if p.received_date > at),
                issued_date=invoice.issued_date,
                due_date=invoice.due_date,
            )
            for invoice, payments in history
            if invoice.issued_date <= at
        ]
        points.append(
            {"week_start": week_start.isoformat(), "dso_days": dso_days(rows, at, period_days)}
        )
    return points


def dashboard_metrics(
    invoices: list[InvoiceRow],
    payments: list[PaymentRow],
    *,
    as_of: date,
    period_days: int = DSO_PERIOD_DAYS,
    recovered_cents: int = 0,
    active_cases: int = 0,
    open_promises: int = 0,
    drafts_awaiting_send: int = 0,
    recovery_rate: float = 0.0,
) -> dict[str, Any]:
    """Compose the full `GET /dashboard` payload from the functions above.

    ``recovered_cents`` is the tenant's stored per-case sum (see the function
    of that name above for why it is not derived from ``payments``).
    ``active_cases``, ``open_promises``, ``drafts_awaiting_send`` and
    ``recovery_rate`` are plain tenant-scoped counts/ratio the route fetches;
    ``recovery_rate`` in particular is the same ``ratio()`` call over the same
    ``recovered``/``worked`` query `routes/analytics.py` already runs, so the
    two endpoints never disagree about what recovery rate means.
    """

    return {
        "total_ar_cents": total_ar_cents(invoices),
        "current_cents": current_cents(invoices, as_of),
        "overdue_cents": overdue_cents(invoices, as_of),
        "aging_buckets": aging_buckets(invoices, as_of),
        "recovered_cents": recovered_cents,
        "dso_days": dso_days(invoices, as_of, period_days),
        "active_cases": active_cases,
        "open_promises": open_promises,
        "drafts_awaiting_send": drafts_awaiting_send,
        "recovery_rate": recovery_rate,
        "as_of": as_of.isoformat(),
    }
