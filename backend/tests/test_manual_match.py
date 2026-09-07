"""Unmatched-payments API + manual match (#59, part 2 of #31).

Ambiguous payments sit in the unmatched queue with candidate invoices; a
human picks one. `POST /payments/{id}/match` reuses the exact path's
`apply_match`, so partial vs full behaviour is identical to auto-matching.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app.auth import CurrentUser, current_user
from app.engine.state import SYSTEM, Event, transition
from app.main import app
from app.migrate import run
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


class Tenant:
    """A tenant with a staff user, one customer and helpers to seed rows."""

    def __init__(self, name: str) -> None:
        self.tenant_id, self.user_id, role_id, self.customer_id = uuid4(), uuid4(), uuid4(), uuid4()
        with admin_connection() as conn:
            conn.execute(
                "insert into tenants (id, clerk_org_id, name) values (%s, %s, %s)",
                (self.tenant_id, f"org_{uuid4().hex}", name),
            )
            conn.execute(
                "insert into roles (id, tenant_id, clerk_role, name, rank)"
                " values (%s, %s, 'org:staff', 'staff', 10)",
                (role_id, self.tenant_id),
            )
            conn.execute(
                "insert into users (id, tenant_id, clerk_user_id, email, role_id)"
                " values (%s, %s, %s, %s, %s)",
                (
                    self.user_id,
                    self.tenant_id,
                    f"user_{uuid4().hex}",
                    f"{uuid4().hex}@dev.local",
                    role_id,
                ),
            )
            conn.execute(
                "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
                " values (%s, %s, %s, 'Acme Co', now())",
                (self.customer_id, self.tenant_id, f"c-{uuid4()}"),
            )

    def invoice(self, balance_cents: int, number: str, *, with_case: bool = True) -> UUID:
        invoice_id = uuid4()
        with admin_connection() as conn:
            conn.execute(
                """
                insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                      balance_cents, issued_date, due_date, status, synced_at)
                values (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'Open', now())
                """,
                (
                    invoice_id,
                    self.tenant_id,
                    self.customer_id,
                    f"i-{invoice_id}",
                    number,
                    balance_cents,
                    balance_cents,
                    date(2026, 1, 1),
                    date(2026, 2, 1),
                ),
            )
            if with_case:
                conn.execute(
                    "insert into collection_cases (tenant_id, invoice_id, blocker_type)"
                    " values (%s, %s, 'forgetfulness')",
                    (self.tenant_id, invoice_id),
                )
        if with_case:
            with tenant_connection(self.tenant_id) as conn:
                case_id = self.case_id(invoice_id)
                transition(conn, case_id, Event.DIAGNOSED, actor=SYSTEM)
                transition(conn, case_id, Event.DRAFT_READY, actor=SYSTEM)
                transition(conn, case_id, Event.SENT, actor=SYSTEM)
        return invoice_id

    def payment(self, amount_cents: int) -> UUID:
        payment_id = uuid4()
        with admin_connection() as conn:
            conn.execute(
                """
                insert into payments (id, tenant_id, customer_id, qbo_id, amount_cents,
                                      received_date, payload, synced_at)
                values (%s, %s, %s, %s, %s, %s, %s, now())
                """,
                (
                    payment_id,
                    self.tenant_id,
                    self.customer_id,
                    f"p-{payment_id}",
                    amount_cents,
                    date(2026, 2, 20),
                    Jsonb({"LinkedTxn": []}),
                ),
            )
        return payment_id

    def case_id(self, invoice_id: UUID) -> UUID:
        with admin_connection() as conn:
            row = conn.execute(
                "select id from collection_cases where invoice_id = %s", (invoice_id,)
            ).fetchone()
        assert row is not None
        return row[0]

    def state(self, invoice_id: UUID) -> str:
        with admin_connection() as conn:
            row = conn.execute(
                "select state from collection_cases where invoice_id = %s", (invoice_id,)
            ).fetchone()
        assert row is not None
        return row[0]

    def balance(self, invoice_id: UUID) -> int:
        with admin_connection() as conn:
            row = conn.execute(
                "select balance_cents from invoices where id = %s", (invoice_id,)
            ).fetchone()
        assert row is not None
        return row[0]

    def matched(self, payment_id: UUID) -> tuple[UUID | None, str | None]:
        with admin_connection() as conn:
            row = conn.execute(
                "select matched_invoice_id, matched_by from payments where id = %s",
                (payment_id,),
            ).fetchone()
        assert row is not None
        return row[0], row[1]

    def audit(self, action: str) -> list[tuple[str, UUID | None]]:
        with admin_connection() as conn:
            rows = conn.execute(
                "select actor_type, actor_id from audit_log "
                "where tenant_id = %s and action = %s order by id",
                (self.tenant_id, action),
            ).fetchall()
        return [(row[0], row[1]) for row in rows]

    @contextmanager
    def client(self) -> Iterator[TestClient]:
        app.dependency_overrides[current_user] = lambda: CurrentUser(
            id=self.user_id,
            tenant_id=self.tenant_id,
            clerk_user_id="user_test",
            email="s@dev.local",
            clerk_role="org:staff",
        )
        try:
            yield TestClient(app)
        finally:
            app.dependency_overrides.pop(current_user, None)

    def cleanup(self) -> None:
        with admin_connection() as conn:
            conn.execute("alter table audit_log disable trigger audit_log_append_only")
            try:
                conn.execute("delete from audit_log where tenant_id = %s", (self.tenant_id,))
            finally:
                conn.execute("alter table audit_log enable trigger audit_log_append_only")
            for table in (
                "jobs",
                "promises_to_pay",
                "communications",
                "payments",
                "collection_cases",
                "invoices",
                "customers",
                "users",
                "roles",
            ):
                conn.execute(f"delete from {table} where tenant_id = %s", (self.tenant_id,))
            conn.execute("delete from tenants where id = %s", (self.tenant_id,))


@pytest.fixture
def t() -> Iterator[Tenant]:
    run(DATABASE_URL)
    tenant = Tenant("Manual Match Tenant")
    yield tenant
    tenant.cleanup()


@pytest.fixture
def other() -> Iterator[Tenant]:
    tenant = Tenant("Other Tenant")
    yield tenant
    tenant.cleanup()


def test_unmatched_lists_candidates_ordered_by_amount_distance(t: Tenant) -> None:
    far = t.invoice(90_000, "INV-FAR", with_case=False)
    near = t.invoice(31_000, "INV-NEAR", with_case=False)
    exact_ish = t.invoice(30_500, "INV-CLOSE", with_case=False)
    t.invoice(0, "INV-PAID", with_case=False)  # closed invoices are never candidates
    payment_id = t.payment(30_000)

    with t.client() as client:
        r = client.get("/payments/unmatched")
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [item["id"] for item in items] == [str(payment_id)]
    assert items[0]["amount_cents"] == 30_000
    assert items[0]["customer"]["name"] == "Acme Co"
    assert [c["id"] for c in items[0]["candidates"]] == [str(exact_ish), str(near), str(far)]
    assert items[0]["candidates"][0]["balance_cents"] == 30_500


def test_cross_tenant_invoice_is_404(t: Tenant, other: Tenant) -> None:
    foreign_invoice = other.invoice(30_000, "INV-X", with_case=False)
    payment_id = t.payment(30_000)

    with t.client() as client:
        r = client.post(f"/payments/{payment_id}/match", json={"invoice_id": str(foreign_invoice)})
    assert r.status_code == 404
    assert t.matched(payment_id) == (None, None)
    assert other.balance(foreign_invoice) == 30_000

    with other.client() as client:
        r = client.post(f"/payments/{payment_id}/match", json={"invoice_id": str(foreign_invoice)})
    assert r.status_code == 404  # the payment is not theirs either


def test_partial_match_reduces_balance_and_keeps_case_open(t: Tenant) -> None:
    invoice_id = t.invoice(50_000, "INV-1")
    payment_id = t.payment(20_000)

    with t.client() as client:
        r = client.post(f"/payments/{payment_id}/match", json={"invoice_id": str(invoice_id)})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["balance_cents"] == 30_000
    assert body["case"] == {"id": str(t.case_id(invoice_id)), "state": "CONTACTED"}
    assert t.matched(payment_id) == (invoice_id, "human")
    assert t.balance(invoice_id) == 30_000
    assert t.state(invoice_id) == "CONTACTED"
    assert t.audit("payment_matched") == [("user", t.user_id)]


def test_full_match_closes_case(t: Tenant) -> None:
    invoice_id = t.invoice(50_000, "INV-1")
    payment_id = t.payment(50_000)

    with t.client() as client:
        r = client.post(f"/payments/{payment_id}/match", json={"invoice_id": str(invoice_id)})
    assert r.status_code == 200, r.text
    assert r.json()["case"]["state"] == "CLOSED"
    assert t.balance(invoice_id) == 0
    assert t.state(invoice_id) == "CLOSED"
    assert t.audit("case_transition")[-1] == ("user", t.user_id)


def test_amount_over_balance_is_422(t: Tenant) -> None:
    invoice_id = t.invoice(10_000, "INV-1", with_case=False)
    payment_id = t.payment(20_000)

    with t.client() as client:
        r = client.post(f"/payments/{payment_id}/match", json={"invoice_id": str(invoice_id)})
    assert r.status_code == 422
    assert t.matched(payment_id) == (None, None)


def test_rematch_is_409_but_same_key_replays(t: Tenant) -> None:
    invoice_id = t.invoice(50_000, "INV-1")
    other_invoice = t.invoice(50_000, "INV-2", with_case=False)
    payment_id = t.payment(50_000)

    with t.client() as client:
        first = client.post(
            f"/payments/{payment_id}/match",
            json={"invoice_id": str(invoice_id)},
            headers={"Idempotency-Key": "k-59"},
        )
        assert first.status_code == 200, first.text
        replay = client.post(
            f"/payments/{payment_id}/match",
            json={"invoice_id": str(invoice_id)},
            headers={"Idempotency-Key": "k-59"},
        )
        assert replay.status_code == 200
        assert replay.json() == first.json()
        again = client.post(
            f"/payments/{payment_id}/match", json={"invoice_id": str(other_invoice)}
        )
        assert again.status_code == 409

    assert t.matched(payment_id) == (invoice_id, "human")
    assert t.balance(invoice_id) == 0
    assert t.balance(other_invoice) == 50_000
    assert len(t.audit("payment_matched")) == 1
    with t.client() as client:
        assert client.get("/payments/unmatched").json()["items"] == []
