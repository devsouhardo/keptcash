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
from datetime import date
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
    """Dollars recovered — the product's headline number.

    Hardcoded to zero until issue #32 defines attribution.  Summing every
    payment here would be wrong and flattering: it would credit the AI for money
    that would have arrived anyway.  The field exists now so the dashboard
    contract and its consumers are stable; #32 fills it in.
    """

    return 0


def dashboard_metrics(
    invoices: list[InvoiceRow],
    payments: list[PaymentRow],
    *,
    as_of: date,
    period_days: int = DSO_PERIOD_DAYS,
) -> dict[str, Any]:
    """Compose the full `GET /dashboard` payload from the functions above."""

    return {
        "total_ar_cents": total_ar_cents(invoices),
        "current_cents": current_cents(invoices, as_of),
        "overdue_cents": overdue_cents(invoices, as_of),
        "aging_buckets": aging_buckets(invoices, as_of),
        "recovered_cents": recovered_cents(payments),
        "dso_days": dso_days(invoices, as_of, period_days),
        "as_of": as_of.isoformat(),
    }
