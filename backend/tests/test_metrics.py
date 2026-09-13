"""TDD coverage for the deterministic dashboard money math.

Every fixture here is hand-computed: the point of these tests is that a human
can verify the arithmetic by reading them.  Golden rule 3 — no LLM is anywhere
near these numbers — and golden rule 1 — every money value is integer cents.

These tests are deliberately database-free so they run in CI, where the backend
job has no Postgres.  The one endpoint test that needs rows carries its own
skip guard.
"""

from __future__ import annotations

import os
from datetime import date
from uuid import uuid4

import psycopg
import pytest

from app.metrics import (
    BUCKET_LABELS,
    InvoiceRow,
    PaymentRow,
    aging_buckets,
    dashboard_metrics,
    days_overdue,
    dso_days,
    recovered_cents,
)

AS_OF = date(2026, 9, 1)
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")


def _db_reachable() -> bool:
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=2) as conn:
            conn.execute("select 1")
        return True
    except psycopg.Error:
        return False


def _invoice(
    *,
    days_past_due: int,
    balance_cents: int,
    amount_cents: int | None = None,
    issued_days_ago: int = 120,
) -> InvoiceRow:
    """Build an invoice whose due date is exactly ``days_past_due`` behind AS_OF."""

    return InvoiceRow(
        amount_cents=balance_cents if amount_cents is None else amount_cents,
        balance_cents=balance_cents,
        issued_date=date.fromordinal(AS_OF.toordinal() - issued_days_ago),
        due_date=date.fromordinal(AS_OF.toordinal() - days_past_due),
    )


def test_days_overdue_counts_whole_days_past_the_due_date() -> None:
    assert days_overdue(_invoice(days_past_due=42, balance_cents=1), AS_OF) == 42
    # Due today is not yet overdue; due tomorrow is negative, never a bucket.
    assert days_overdue(_invoice(days_past_due=0, balance_cents=1), AS_OF) == 0
    assert days_overdue(_invoice(days_past_due=-7, balance_cents=1), AS_OF) == -7


def test_aging_buckets_split_overdue_balances_at_the_documented_boundaries() -> None:
    invoices = [
        _invoice(days_past_due=1, balance_cents=100),
        _invoice(days_past_due=30, balance_cents=200),
        _invoice(days_past_due=31, balance_cents=400),
        _invoice(days_past_due=60, balance_cents=800),
        _invoice(days_past_due=61, balance_cents=1600),
        _invoice(days_past_due=90, balance_cents=3200),
        _invoice(days_past_due=91, balance_cents=6400),
        _invoice(days_past_due=365, balance_cents=12800),
    ]

    assert aging_buckets(invoices, AS_OF) == {
        "0-30": 300,      # 100 + 200 — days 1 and 30
        "31-60": 1200,    # 400 + 800 — days 31 and 60
        "61-90": 4800,    # 1600 + 3200 — days 61 and 90
        "90+": 19200,     # 6400 + 12800 — days 91 and beyond
    }


def test_aging_buckets_exclude_not_yet_due_and_settled_invoices() -> None:
    invoices = [
        _invoice(days_past_due=-1, balance_cents=500),   # not due yet
        _invoice(days_past_due=0, balance_cents=700),    # due today
        _invoice(days_past_due=45, balance_cents=0),     # paid in full
        _invoice(days_past_due=45, balance_cents=-300),  # credit balance
        _invoice(days_past_due=45, balance_cents=900),   # the only bucketed row
    ]

    assert aging_buckets(invoices, AS_OF) == {
        "0-30": 0,
        "31-60": 900,
        "61-90": 0,
        "90+": 0,
    }


def test_aging_buckets_always_carry_every_label_even_with_no_invoices() -> None:
    assert aging_buckets([], AS_OF) == dict.fromkeys(BUCKET_LABELS, 0)


def test_buckets_sum_to_the_overdue_total() -> None:
    invoices = [
        _invoice(days_past_due=-5, balance_cents=1000),
        _invoice(days_past_due=10, balance_cents=2000),
        _invoice(days_past_due=45, balance_cents=3000),
        _invoice(days_past_due=200, balance_cents=4000),
    ]
    metrics = dashboard_metrics(invoices, [], as_of=AS_OF)

    assert sum(metrics["aging_buckets"].values()) == metrics["overdue_cents"] == 9000
    assert metrics["current_cents"] == 1000
    assert metrics["total_ar_cents"] == 10000
    assert metrics["current_cents"] + metrics["overdue_cents"] == metrics["total_ar_cents"]


def test_dso_uses_trailing_period_credit_sales() -> None:
    invoices = [
        # AR = 100_000 cents outstanding.
        _invoice(days_past_due=10, balance_cents=100_000, amount_cents=100_000, issued_days_ago=40),
        # Credit sales inside the trailing 90 days total 300_000 cents.
        _invoice(days_past_due=10, balance_cents=0, amount_cents=200_000, issued_days_ago=80),
        # Issued 91 days ago: outside the window, must not dilute the ratio.
        _invoice(days_past_due=10, balance_cents=0, amount_cents=900_000, issued_days_ago=91),
    ]

    # 100_000 / 300_000 * 90 = 30.0 days
    assert dso_days(invoices, AS_OF) == 30.0


def test_dso_is_zero_when_a_tenant_has_no_credit_sales() -> None:
    assert dso_days([], AS_OF) == 0.0
    # Outstanding AR but nothing issued in the window: still no division by zero.
    stale = [_invoice(days_past_due=400, balance_cents=5000, issued_days_ago=500)]
    assert dso_days(stale, AS_OF) == 0.0


def test_dso_rounds_to_one_decimal_half_up() -> None:
    invoices = [
        _invoice(days_past_due=1, balance_cents=1000, amount_cents=1000, issued_days_ago=10),
        _invoice(days_past_due=1, balance_cents=0, amount_cents=2000, issued_days_ago=10),
    ]
    # 1000 / 3000 * 90 = 30.0 exactly
    assert dso_days(invoices, AS_OF) == 30.0

    seven = [
        _invoice(days_past_due=1, balance_cents=1000, amount_cents=1000, issued_days_ago=10),
        _invoice(days_past_due=1, balance_cents=0, amount_cents=6000, issued_days_ago=10),
    ]
    # 1000 / 7000 * 90 = 12.857... -> 12.9
    assert dso_days(seven, AS_OF) == 12.9


def test_recovered_cents_is_zero_until_attribution_lands() -> None:
    payments = [
        PaymentRow(amount_cents=50_000, received_date=AS_OF),
        PaymentRow(amount_cents=25_000, received_date=AS_OF),
    ]
    # Issue #32 defines what counts as "recovered"; until then the field exists
    # but must not claim credit for every payment that happens to arrive.
    assert recovered_cents(payments) == 0


def test_zero_invoice_tenant_returns_the_full_shape_with_zeros() -> None:
    metrics = dashboard_metrics([], [], as_of=AS_OF)

    assert metrics == {
        "total_ar_cents": 0,
        "current_cents": 0,
        "overdue_cents": 0,
        "aging_buckets": {"0-30": 0, "31-60": 0, "61-90": 0, "90+": 0},
        "recovered_cents": 0,
        "dso_days": 0.0,
        "active_cases": 0,
        "open_promises": 0,
        "drafts_awaiting_send": 0,
        "recovery_rate": 0.0,
        "as_of": "2026-09-01",
    }


def test_every_money_value_is_an_integer_number_of_cents() -> None:
    invoices = [
        _invoice(days_past_due=15, balance_cents=333, amount_cents=999, issued_days_ago=20),
        _invoice(days_past_due=95, balance_cents=667, amount_cents=1001, issued_days_ago=100),
    ]
    metrics = dashboard_metrics(invoices, [], as_of=AS_OF)

    money = [
        metrics["total_ar_cents"],
        metrics["current_cents"],
        metrics["overdue_cents"],
        metrics["recovered_cents"],
        *metrics["aging_buckets"].values(),
    ]
    for value in money:
        assert isinstance(value, int) and not isinstance(value, bool)


@pytest.mark.skipif(
    not _db_reachable(),
    reason=f"DATABASE_URL ({DATABASE_URL}) is unreachable; start it with scripts/dev-local.sh up",
)
def test_dashboard_endpoint_returns_the_documented_shape_for_a_tenant() -> None:
    from fastapi.testclient import TestClient

    from app.auth import CurrentUser, current_user
    from app.main import app
    from app.migrate import run
    from app.tenancy import admin_connection

    run(DATABASE_URL)
    tenant_id = uuid4()
    user_id = uuid4()
    role_id = uuid4()
    customer_id = uuid4()

    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, clerk_org_id, name) values (%s, %s, %s)",
            (tenant_id, f"org_dash_{uuid4().hex}", "Dashboard Test Tenant"),
        )
        conn.execute(
            """
            insert into roles (id, tenant_id, clerk_role, name, rank)
            values (%s, %s, 'org:staff', 'staff', 10)
            """,
            (role_id, tenant_id),
        )
        conn.execute(
            """
            insert into users (id, tenant_id, clerk_user_id, email, role_id)
            values (%s, %s, %s, %s, %s)
            """,
            (
                user_id,
                tenant_id,
                f"user_dash_{uuid4().hex}",
                f"dash-{uuid4().hex}@dev.local",
                role_id,
            ),
        )
        conn.execute(
            """
            insert into customers (id, tenant_id, qbo_id, name, synced_at)
            values (%s, %s, %s, %s, now())
            """,
            (customer_id, tenant_id, f"cust-{uuid4().hex}", "Dashboard Customer"),
        )
        conn.execute(
            """
            insert into invoices (tenant_id, customer_id, qbo_id, number, amount_cents,
                                  balance_cents, issued_date, due_date, status, synced_at)
            values (%s, %s, %s, 'INV-DASH-1', 250000, 250000,
                    current_date - 60, current_date - 45, 'Open', now())
            """,
            (tenant_id, customer_id, f"inv-{uuid4().hex}"),
        )

    app.dependency_overrides[current_user] = lambda: CurrentUser(
        id=user_id,
        tenant_id=tenant_id,
        clerk_user_id="user_dash",
        email="dash@dev.local",
        clerk_role="org:staff",
    )
    try:
        response = TestClient(app).get("/dashboard")
        assert response.status_code == 200
        body = response.json()
        assert set(body) == {
            "total_ar_cents",
            "current_cents",
            "overdue_cents",
            "aging_buckets",
            "recovered_cents",
            "dso_days",
            "active_cases",
            "open_promises",
            "drafts_awaiting_send",
            "recovery_rate",
            "as_of",
        }
        assert body["total_ar_cents"] == 250000
        assert body["overdue_cents"] == 250000
        assert body["current_cents"] == 0
        assert body["aging_buckets"]["31-60"] == 250000
        assert body["recovered_cents"] == 0
        # No collection case for this tenant's invoice: every §207 tile is zero.
        assert body["active_cases"] == 0
        assert body["open_promises"] == 0
        assert body["drafts_awaiting_send"] == 0
        assert body["recovery_rate"] == 0.0
    finally:
        app.dependency_overrides.pop(current_user, None)
        with admin_connection() as conn:
            conn.execute("delete from invoices where tenant_id = %s", (tenant_id,))
            conn.execute("delete from customers where tenant_id = %s", (tenant_id,))
            conn.execute("delete from users where tenant_id = %s", (tenant_id,))
            conn.execute("delete from roles where tenant_id = %s", (tenant_id,))
            conn.execute("delete from tenants where id = %s", (tenant_id,))
