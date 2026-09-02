"""Rule-based blocker diagnosis (#48): deterministic rules, no LLM.

One test per rule, plus: a fabricated evidence id fails the run, and a case
no rule matches is handed to the LLM sibling via `diagnose_case_llm`.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from app.engine import diagnose
from app.engine.diagnose import EvidenceError, Rule, diagnose_case
from app.engine.state import SYSTEM, Event, transition
from app.migrate import run
from app.queue import Job
from app.tenancy import admin_connection, tenant_connection
from app.worker import HANDLERS

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")
TODAY = datetime.now(UTC).date()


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


def _days_ago(days: int) -> date:
    return TODAY - timedelta(days=days)


class Scenario:
    """Builds one tenant/customer and cases on demand; cleans up after."""

    def __init__(self) -> None:
        run(DATABASE_URL)
        self.tenant_id = uuid4()
        self.customer_id = uuid4()
        with admin_connection() as conn:
            conn.execute(
                "insert into tenants (id, name) values (%s, %s)", (self.tenant_id, "Diag Tenant")
            )
            conn.execute(
                "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
                " values (%s, %s, 'c-1', 'Acme Co', now())",
                (self.customer_id, self.tenant_id),
            )

    def invoice(self, *, days_overdue: int, po_reference: str | None = "PO-1") -> UUID:
        invoice_id = uuid4()
        with admin_connection() as conn:
            conn.execute(
                """
                insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                      balance_cents, issued_date, due_date, po_reference, status,
                                      synced_at)
                values (%s, %s, %s, %s, %s, 50000, 50000, %s, %s, %s, 'Open', now())
                """,
                (
                    invoice_id,
                    self.tenant_id,
                    self.customer_id,
                    f"i-{invoice_id.hex[:8]}",
                    f"INV-{invoice_id.hex[:6]}",
                    _days_ago(days_overdue + 30),
                    _days_ago(days_overdue),
                    po_reference,
                ),
            )
        return invoice_id

    def case(self, invoice_id: UUID) -> UUID:
        """A case in DIAGNOSING, reached through the real transition."""
        case_id = uuid4()
        with admin_connection() as conn:
            conn.execute(
                "insert into collection_cases (id, tenant_id, invoice_id) values (%s, %s, %s)",
                (case_id, self.tenant_id, invoice_id),
            )
        with tenant_connection(self.tenant_id) as conn:
            transition(conn, case_id, Event.DIAGNOSED, actor=SYSTEM)
        return case_id

    def contact(self, *, bounced: bool) -> UUID:
        contact_id = uuid4()
        with admin_connection() as conn:
            conn.execute(
                "insert into contacts (id, tenant_id, customer_id, email, is_billing, bounced_at)"
                " values (%s, %s, %s, 'ap@acme.example', true, %s)",
                (
                    contact_id,
                    self.tenant_id,
                    self.customer_id,
                    datetime.now(UTC) if bounced else None,
                ),
            )
        return contact_id

    def paid_invoice(self, *, delay_days: int) -> None:
        """A settled invoice whose payment landed `delay_days` after its due date."""
        invoice_id = self.invoice(days_overdue=200)
        with admin_connection() as conn:
            conn.execute("update invoices set balance_cents = 0 where id = %s", (invoice_id,))
            conn.execute(
                """
                insert into payments (tenant_id, customer_id, qbo_id, amount_cents, received_date,
                                      matched_invoice_id, matched_by, synced_at)
                values (%s, %s, %s, 50000, %s, %s, 'exact', now())
                """,
                (
                    self.tenant_id,
                    self.customer_id,
                    f"p-{uuid4().hex[:8]}",
                    _days_ago(200 - delay_days),
                    invoice_id,
                ),
            )

    def dispute(self, case_id: UUID, *, resolved: bool) -> UUID:
        dispute_id = uuid4()
        with admin_connection() as conn:
            conn.execute(
                "insert into disputes (id, tenant_id, case_id, reason_claimed, resolution)"
                " values (%s, %s, %s, 'amount wrong', %s)",
                (dispute_id, self.tenant_id, case_id, "credited" if resolved else None),
            )
        return dispute_id

    def run_diagnosis(self, case_id: UUID) -> None:
        job = Job(
            id=uuid4(),
            tenant_id=self.tenant_id,
            kind="diagnose_case",
            payload={"case_id": str(case_id)},
            run_at=datetime.now(UTC),
            claimed_at=None,
            finished_at=None,
            attempts=1,
            last_error=None,
            status="running",
        )
        with tenant_connection(self.tenant_id) as conn:
            diagnose_case(conn, job)

    def case_row(self, case_id: UUID) -> tuple[Any, ...]:
        with admin_connection() as conn:
            row = conn.execute(
                "select state, blocker_type, blocker_confidence, evidence"
                " from collection_cases where id = %s",
                (case_id,),
            ).fetchone()
        assert row is not None
        return row

    def jobs(self, kind: str) -> list[dict[str, object]]:
        with admin_connection() as conn:
            rows = conn.execute(
                "select payload from jobs where tenant_id = %s and kind = %s",
                (self.tenant_id, kind),
            ).fetchall()
        return [row[0] for row in rows]

    def risk_scores(self, case_id: UUID) -> list[tuple[Any, ...]]:
        with admin_connection() as conn:
            return conn.execute(
                "select score, method, features from risk_scores where case_id = %s", (case_id,)
            ).fetchall()

    def cleanup(self) -> None:
        with admin_connection() as conn:
            conn.execute("alter table audit_log disable trigger audit_log_append_only")
            try:
                conn.execute("delete from audit_log where tenant_id = %s", (self.tenant_id,))
            finally:
                conn.execute("alter table audit_log enable trigger audit_log_append_only")
            for table in (
                "jobs",
                "risk_scores",
                "disputes",
                "collection_cases",
                "payments",
                "contacts",
                "invoices",
                "customers",
            ):
                conn.execute(f"delete from {table} where tenant_id = %s", (self.tenant_id,))
            conn.execute("delete from tenants where id = %s", (self.tenant_id,))


@pytest.fixture
def scenario() -> Iterator[Scenario]:
    s = Scenario()
    yield s
    s.cleanup()


def test_registered_handler() -> None:
    assert HANDLERS["diagnose_case"] is diagnose_case


def test_null_po_is_missing_po(scenario: Scenario) -> None:
    invoice_id = scenario.invoice(days_overdue=20, po_reference=None)
    case_id = scenario.case(invoice_id)

    scenario.run_diagnosis(case_id)

    state, blocker, confidence, evidence = scenario.case_row(case_id)
    assert (state, blocker, confidence) == ("DIAGNOSING", "missing_po", pytest.approx(0.9))
    assert evidence == [
        {
            "entity": "invoice",
            "id": str(invoice_id),
            "field": "po_reference",
            "note": "invoice carries no PO reference",
        }
    ]
    assert scenario.jobs("draft_email") == [{"case_id": str(case_id)}]
    assert scenario.jobs("diagnose_case_llm") == []


def test_bounced_billing_contact_is_wrong_contact(scenario: Scenario) -> None:
    contact_id = scenario.contact(bounced=True)
    case_id = scenario.case(scenario.invoice(days_overdue=20))

    scenario.run_diagnosis(case_id)

    _, blocker, confidence, evidence = scenario.case_row(case_id)
    assert (blocker, confidence) == ("wrong_contact", pytest.approx(0.9))
    assert evidence[0]["entity"] == "contact"
    assert evidence[0]["id"] == str(contact_id)
    assert evidence[0]["field"] == "bounced_at"
    assert scenario.jobs("draft_email") == [{"case_id": str(case_id)}]


def test_prior_disputes_and_fresh_overdue_is_billing_error(scenario: Scenario) -> None:
    scenario.contact(bounced=False)
    old_case = scenario.case(scenario.invoice(days_overdue=120))
    dispute_id = scenario.dispute(old_case, resolved=True)
    case_id = scenario.case(scenario.invoice(days_overdue=10))

    scenario.run_diagnosis(case_id)

    _, blocker, confidence, evidence = scenario.case_row(case_id)
    assert (blocker, confidence) == ("billing_error", pytest.approx(0.7))
    expected = {"entity": "dispute", "id": str(dispute_id), "field": "reason_claimed"}
    assert expected.items() <= evidence[0].items()
    assert scenario.jobs("draft_email") == [{"case_id": str(case_id)}]


def test_within_usual_delay_and_clean_history_is_forgetfulness(scenario: Scenario) -> None:
    scenario.contact(bounced=False)
    scenario.paid_invoice(delay_days=20)
    scenario.paid_invoice(delay_days=30)
    case_id = scenario.case(scenario.invoice(days_overdue=15))

    scenario.run_diagnosis(case_id)

    _, blocker, confidence, evidence = scenario.case_row(case_id)
    assert (blocker, confidence) == ("forgetfulness", pytest.approx(0.8))
    assert {e["entity"] for e in evidence} == {"invoice", "customer"}
    assert scenario.jobs("draft_email") == [{"case_id": str(case_id)}]


def test_no_rule_hands_off_to_llm(scenario: Scenario) -> None:
    scenario.contact(bounced=False)
    scenario.paid_invoice(delay_days=5)
    case_id = scenario.case(scenario.invoice(days_overdue=60))  # far beyond usual delay

    scenario.run_diagnosis(case_id)

    state, blocker, confidence, evidence = scenario.case_row(case_id)
    assert (state, blocker, confidence, evidence) == ("DIAGNOSING", None, None, [])
    assert scenario.jobs("diagnose_case_llm") == [{"case_id": str(case_id)}]
    assert scenario.jobs("draft_email") == []


def test_every_diagnosis_writes_a_heuristic_risk_score(scenario: Scenario) -> None:
    hit = scenario.case(scenario.invoice(days_overdue=20, po_reference=None))
    miss = scenario.case(scenario.invoice(days_overdue=60))

    scenario.run_diagnosis(hit)
    scenario.run_diagnosis(miss)

    for case_id in (hit, miss):
        rows = scenario.risk_scores(case_id)
        assert len(rows) == 1
        score, method, features = rows[0]
        assert 0.0 <= score <= 1.0
        assert method == "heuristic"
        assert {"po_reference_missing", "days_overdue", "dispute_count"} <= set(features)


def test_fabricated_evidence_id_fails_the_run(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_id = uuid4()
    monkeypatch.setattr(
        diagnose,
        "RULES",
        [
            Rule(
                predicate=lambda f: True,
                blocker_type="missing_po",
                confidence=0.9,
                evidence=lambda f: [
                    {"entity": "invoice", "id": str(fake_id), "field": "po_reference", "note": "x"}
                ],
            )
        ],
    )
    case_id = scenario.case(scenario.invoice(days_overdue=20))

    with pytest.raises(EvidenceError):
        scenario.run_diagnosis(case_id)

    assert scenario.case_row(case_id)[1:] == (None, None, [])
    assert scenario.jobs("draft_email") == []
