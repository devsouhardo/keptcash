"""Exact payment auto-match + case close (#58, part 1 of #31).

Policy: exact match auto, EVERYTHING else waits for a human. A payment is
matched automatically only when (a) QBO's own linkage names exactly one
invoice, or (b) its amount equals the balance of exactly one open invoice of
the same customer. Anything ambiguous stays in the unmatched queue.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.engine.matching import match_payments
from app.engine.state import SYSTEM, Event, transition
from app.migrate import run
from app.queue import Job
from app.tenancy import admin_connection, tenant_connection

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")


def _db_reachable() -> bool:
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=2) as conn:
            conn.execute("select 1")
        return True
    except psycopg.Error:
        return False


pytestmark = pytest.mark.skipif(
    not _db_reachable(),
    reason=f"DATABASE_URL ({DATABASE_URL}) is unreachable; start it with scripts/dev-local.sh up",
)

BALANCE_CENTS = 50_000


@dataclass(frozen=True)
class Scenario:
    tenant_id: UUID
    customer_id: UUID
    invoice_id: UUID
    case_id: UUID


@pytest.fixture
def scenario() -> Iterator[Scenario]:
    run(DATABASE_URL)
    tenant_id, customer_id = uuid4(), uuid4()
    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, name, settings) values (%s, %s, %s)",
            (tenant_id, "Matching Test", Jsonb({})),
        )
        conn.execute(
            "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
            " values (%s, %s, %s, %s, now())",
            (customer_id, tenant_id, f"m-{customer_id}", "Acme"),
        )
    s = Scenario(tenant_id, customer_id, uuid4(), uuid4())
    _insert_invoice(s, s.invoice_id, BALANCE_CENTS, "INV-1")
    _insert_case(s, s.case_id, s.invoice_id)
    with tenant_connection(tenant_id) as conn:
        transition(conn, s.case_id, Event.DIAGNOSED, actor=SYSTEM)
        transition(conn, s.case_id, Event.DRAFT_READY, actor=SYSTEM)
        transition(conn, s.case_id, Event.SENT, actor=SYSTEM)
        transition(conn, s.case_id, Event.REPLY_PROMISE, actor=SYSTEM)

    yield s

    with admin_connection() as conn:
        conn.execute("delete from jobs where tenant_id = %s", (tenant_id,))
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        for table in (
            "promises_to_pay",
            "communications",
            "payments",
            "collection_cases",
            "invoices",
            "customers",
        ):
            conn.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


def _insert_invoice(s: Scenario, invoice_id: UUID, balance_cents: int, number: str) -> None:
    with admin_connection() as conn:
        conn.execute(
            """
            insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                  balance_cents, issued_date, due_date, status, synced_at)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'Open', now())
            """,
            (
                invoice_id,
                s.tenant_id,
                s.customer_id,
                f"m-{invoice_id}",
                number,
                balance_cents,
                balance_cents,
                date(2026, 1, 1),
                date(2026, 2, 1),
            ),
        )


def _insert_case(s: Scenario, case_id: UUID, invoice_id: UUID) -> None:
    with admin_connection() as conn:
        conn.execute(
            "insert into collection_cases (id, tenant_id, invoice_id, blocker_type)"
            " values (%s, %s, %s, 'forgetfulness')",
            (case_id, s.tenant_id, invoice_id),
        )


def _insert_promise(s: Scenario) -> UUID:
    communication_id, promise_id = uuid4(), uuid4()
    with admin_connection() as conn:
        conn.execute(
            """
            insert into communications (id, tenant_id, case_id, direction, sent_body)
            values (%s, %s, %s, 'inbound', 'promise reply')
            """,
            (communication_id, s.tenant_id, s.case_id),
        )
        conn.execute(
            """
            insert into promises_to_pay
              (id, tenant_id, case_id, amount_cents, promised_date, source_communication_id, status)
            values (%s, %s, %s, %s, %s, %s, 'open')
            """,
            (promise_id, s.tenant_id, s.case_id, BALANCE_CENTS, date(2026, 3, 1), communication_id),
        )
    return promise_id


def _insert_payment(
    s: Scenario,
    amount_cents: int,
    *,
    customer_id: UUID | None,
    linked_invoice_ids: list[UUID] | None = None,
) -> UUID:
    payment_id = uuid4()
    payload = {
        "LinkedTxn": [
            {"TxnId": f"m-{invoice_id}", "TxnType": "Invoice"}
            for invoice_id in (linked_invoice_ids or [])
        ]
    }
    with admin_connection() as conn:
        conn.execute(
            """
            insert into payments (id, tenant_id, customer_id, qbo_id, amount_cents,
                                  received_date, payload, synced_at)
            values (%s, %s, %s, %s, %s, %s, %s, now())
            """,
            (
                payment_id,
                s.tenant_id,
                customer_id,
                f"pay-{payment_id}",
                amount_cents,
                date(2026, 2, 20),
                Jsonb(payload),
            ),
        )
    return payment_id


def _run(s: Scenario) -> None:
    job = Job(
        id=uuid4(),
        tenant_id=s.tenant_id,
        kind="match_payments",
        payload={},
        run_at=datetime.now(UTC),
        claimed_at=None,
        finished_at=None,
        attempts=1,
        last_error=None,
        status="running",
    )
    with tenant_connection(s.tenant_id) as conn:
        match_payments(conn, job)


def _payment(payment_id: UUID) -> tuple[UUID | None, str | None]:
    with admin_connection() as conn:
        row = conn.execute(
            "select matched_invoice_id, matched_by from payments where id = %s", (payment_id,)
        ).fetchone()
    assert row is not None
    return row[0], row[1]


def _balance(invoice_id: UUID) -> int:
    with admin_connection() as conn:
        row = conn.execute(
            "select balance_cents from invoices where id = %s", (invoice_id,)
        ).fetchone()
    assert row is not None
    return row[0]


def _state(case_id: UUID) -> str:
    with admin_connection() as conn:
        row = conn.execute(
            "select state from collection_cases where id = %s", (case_id,)
        ).fetchone()
    assert row is not None
    return row[0]


def _promise_status(promise_id: UUID) -> str:
    with admin_connection() as conn:
        row = conn.execute(
            "select status from promises_to_pay where id = %s", (promise_id,)
        ).fetchone()
    assert row is not None
    return row[0]


def _audit_actions(s: Scenario, action: str) -> int:
    with admin_connection() as conn:
        row = conn.execute(
            "select count(*) from audit_log where tenant_id = %s and action = %s",
            (s.tenant_id, action),
        ).fetchone()
    assert row is not None
    return row[0]


def test_single_exact_candidate_matches_closes_case_and_keeps_promise(scenario: Scenario) -> None:
    promise_id = _insert_promise(scenario)
    payment_id = _insert_payment(scenario, BALANCE_CENTS, customer_id=scenario.customer_id)

    _run(scenario)

    assert _payment(payment_id) == (scenario.invoice_id, "exact")
    assert _balance(scenario.invoice_id) == 0
    assert _state(scenario.case_id) == "CLOSED"
    assert _promise_status(promise_id) == "kept"
    assert _audit_actions(scenario, "payment_matched") == 1


def test_two_same_amount_invoices_leave_payment_untouched(scenario: Scenario) -> None:
    _insert_invoice(scenario, uuid4(), BALANCE_CENTS, "INV-2")
    payment_id = _insert_payment(scenario, BALANCE_CENTS, customer_id=scenario.customer_id)

    _run(scenario)

    assert _payment(payment_id) == (None, None)
    assert _balance(scenario.invoice_id) == BALANCE_CENTS
    assert _state(scenario.case_id) == "PROMISE_TO_PAY"


def test_partial_amount_leaves_payment_untouched(scenario: Scenario) -> None:
    payment_id = _insert_payment(scenario, BALANCE_CENTS - 1, customer_id=scenario.customer_id)

    _run(scenario)

    assert _payment(payment_id) == (None, None)
    assert _balance(scenario.invoice_id) == BALANCE_CENTS
    assert _state(scenario.case_id) == "PROMISE_TO_PAY"


def test_unknown_customer_leaves_payment_untouched(scenario: Scenario) -> None:
    payment_id = _insert_payment(scenario, BALANCE_CENTS, customer_id=None)

    _run(scenario)

    assert _payment(payment_id) == (None, None)
    assert _state(scenario.case_id) == "PROMISE_TO_PAY"


def test_qbo_linked_payment_matches_even_when_amounts_differ(scenario: Scenario) -> None:
    # A credit memo covered part of the invoice; QBO's linkage is ground truth.
    _insert_invoice(scenario, uuid4(), BALANCE_CENTS - 10_000, "INV-3")
    payment_id = _insert_payment(
        scenario,
        BALANCE_CENTS - 10_000,
        customer_id=scenario.customer_id,
        linked_invoice_ids=[scenario.invoice_id],
    )

    _run(scenario)

    assert _payment(payment_id) == (scenario.invoice_id, "exact")
    assert _balance(scenario.invoice_id) == 0
    assert _state(scenario.case_id) == "CLOSED"


def test_linkage_to_several_invoices_is_ambiguous(scenario: Scenario) -> None:
    other = uuid4()
    _insert_invoice(scenario, other, 10_000, "INV-4")
    payment_id = _insert_payment(
        scenario,
        BALANCE_CENTS + 10_000,
        customer_id=scenario.customer_id,
        linked_invoice_ids=[scenario.invoice_id, other],
    )

    _run(scenario)

    assert _payment(payment_id) == (None, None)
    assert _balance(scenario.invoice_id) == BALANCE_CENTS


def test_rerun_is_idempotent(scenario: Scenario) -> None:
    payment_id = _insert_payment(scenario, BALANCE_CENTS, customer_id=scenario.customer_id)

    _run(scenario)
    _run(scenario)

    assert _payment(payment_id) == (scenario.invoice_id, "exact")
    assert _audit_actions(scenario, "payment_matched") == 1
    assert _audit_actions(scenario, "case_transition") == 5  # 4 setup + 1 PAID
