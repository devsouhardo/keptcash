"""Communications thread API (#30): GET /communications?case_id=."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.auth import CurrentUser, current_user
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


class Thread:
    """A tenant with one case and a handful of communications on it."""

    def __init__(self) -> None:
        run(DATABASE_URL)
        self.tenant_id, self.user_id, role_id = uuid4(), uuid4(), uuid4()
        customer_id, invoice_id, other_invoice_id = uuid4(), uuid4(), uuid4()
        self.case_id = uuid4()
        self.other_case_id = uuid4()
        with admin_connection() as conn:
            conn.execute(
                "insert into tenants (id, clerk_org_id, name) values (%s, %s, %s)",
                (self.tenant_id, f"org_{uuid4().hex}", "Comms Tenant"),
            )
            conn.execute(
                "insert into roles (id, tenant_id, clerk_role, name, rank)"
                " values (%s, %s, 'org:staff', 'staff', 10)",
                (role_id, self.tenant_id),
            )
            conn.execute(
                "insert into users (id, tenant_id, clerk_user_id, email, role_id)"
                " values (%s, %s, %s, %s, %s)",
                (self.user_id, self.tenant_id, f"user_{uuid4().hex}", "s@dev.local", role_id),
            )
            conn.execute(
                "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
                " values (%s, %s, 'c', 'Acme Co', now())",
                (customer_id, self.tenant_id),
            )
            conn.execute(
                """
                insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                      balance_cents, issued_date, due_date, status, synced_at)
                values (%s, %s, %s, 'i', 'INV-30', 50000, 50000, %s, %s, 'Open', now())
                """,
                (invoice_id, self.tenant_id, customer_id, date(2026, 6, 1), date(2026, 7, 1)),
            )
            conn.execute(
                """
                insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                      balance_cents, issued_date, due_date, status, synced_at)
                values (%s, %s, %s, 'i2', 'INV-31', 20000, 20000, %s, %s, 'Open', now())
                """,
                (other_invoice_id, self.tenant_id, customer_id, date(2026, 6, 1), date(2026, 7, 1)),
            )
            conn.execute(
                "insert into collection_cases (id, tenant_id, invoice_id) values (%s, %s, %s)",
                (self.case_id, self.tenant_id, invoice_id),
            )
            conn.execute(
                "insert into collection_cases (id, tenant_id, invoice_id) values (%s, %s, %s)",
                (self.other_case_id, self.tenant_id, other_invoice_id),
            )
            self.outbound_id = uuid4()
            conn.execute(
                """
                insert into communications
                    (id, tenant_id, case_id, direction, draft_body, sent_body, occurred_at)
                values (%s, %s, %s, 'outbound', 'Hi, invoice is overdue.',
                        'Hi there, invoice is overdue.', now() - interval '2 days')
                """,
                (self.outbound_id, self.tenant_id, self.case_id),
            )
            self.inbound_id = uuid4()
            conn.execute(
                """
                insert into communications
                    (id, tenant_id, case_id, direction, sent_body, classification,
                     classification_confidence, occurred_at)
                values (%s, %s, %s, 'inbound', 'We will pay next week.', 'PAYMENT_SCHEDULED',
                        0.42, now() - interval '1 day')
                """,
                (self.inbound_id, self.tenant_id, self.case_id),
            )
            self.other_outbound_id = uuid4()
            conn.execute(
                """
                insert into communications (id, tenant_id, case_id, direction, draft_body)
                values (%s, %s, %s, 'outbound', 'Unrelated case draft')
                """,
                (self.other_outbound_id, self.tenant_id, self.other_case_id),
            )
            self.attachment_id = uuid4()
            conn.execute(
                """
                insert into documents (id, tenant_id, case_id, source, doc_type, filename, content)
                values (%s, %s, %s, 'email_attachment', 'invoice_copy', 'invoice.pdf', 'pdf text')
                """,
                (self.attachment_id, self.tenant_id, self.case_id),
            )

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
            for table in (
                "documents", "communications", "collection_cases", "invoices",
                "customers", "users", "roles",
            ):
                conn.execute(f"delete from {table} where tenant_id = %s", (self.tenant_id,))
            conn.execute("delete from tenants where id = %s", (self.tenant_id,))


@pytest.fixture
def thread() -> Iterator[Thread]:
    t = Thread()
    yield t
    t.cleanup()


def test_thread_lists_only_this_cases_communications_in_order(thread: Thread) -> None:
    with thread.client() as client:
        r = client.get(f"/communications?case_id={thread.case_id}")
    assert r.status_code == 200, r.text
    body = r.json()
    ids = [item["id"] for item in body["items"]]
    assert ids == [str(thread.outbound_id), str(thread.inbound_id)]


def test_outbound_edited_flag_and_inbound_classification(thread: Thread) -> None:
    with thread.client() as client:
        body = client.get(f"/communications?case_id={thread.case_id}").json()
    outbound, inbound = body["items"]
    assert outbound["direction"] == "outbound"
    assert outbound["draft_body"] == "Hi, invoice is overdue."
    assert outbound["sent_body"] == "Hi there, invoice is overdue."
    assert outbound["edited"] is True

    assert inbound["direction"] == "inbound"
    assert inbound["classification"] == "PAYMENT_SCHEDULED"
    assert inbound["classification_confidence"] == pytest.approx(0.42)
    assert inbound["edited"] is False


def test_attachments_listed_for_the_case(thread: Thread) -> None:
    with thread.client() as client:
        body = client.get(f"/communications?case_id={thread.case_id}").json()
    assert [a["id"] for a in body["attachments"]] == [str(thread.attachment_id)]
    assert body["attachments"][0]["filename"] == "invoice.pdf"


def test_unknown_case_is_404(thread: Thread) -> None:
    with thread.client() as client:
        r = client.get(f"/communications?case_id={uuid4()}")
    assert r.status_code == 404


def test_case_in_another_tenant_is_404_never_403(thread: Thread) -> None:
    foreign_tenant_id = uuid4()
    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, clerk_org_id, name) values (%s, %s, 'Foreign')",
            (foreign_tenant_id, f"org_{uuid4().hex}"),
        )
    foreign_case_id = uuid4()
    try:
        with tenant_connection(foreign_tenant_id) as conn:
            customer_id, invoice_id = uuid4(), uuid4()
            conn.execute(
                "insert into customers (id, tenant_id, qbo_id, name, synced_at)"
                " values (%s, %s, 'c2', 'Foreign Co', now())",
                (customer_id, foreign_tenant_id),
            )
            conn.execute(
                """
                insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                                      balance_cents, issued_date, due_date, status, synced_at)
                values (%s, %s, %s, 'i2', 'INV-F', 100, 100, %s, %s, 'Open', now())
                """,
                (invoice_id, foreign_tenant_id, customer_id, date(2026, 6, 1), date(2026, 7, 1)),
            )
            conn.execute(
                "insert into collection_cases (id, tenant_id, invoice_id) values (%s, %s, %s)",
                (foreign_case_id, foreign_tenant_id, invoice_id),
            )
        with thread.client() as client:
            r = client.get(f"/communications?case_id={foreign_case_id}")
        assert r.status_code == 404
    finally:
        with admin_connection() as conn:
            for table in ("collection_cases", "invoices", "customers"):
                conn.execute(f"delete from {table} where tenant_id = %s", (foreign_tenant_id,))
            conn.execute("delete from tenants where id = %s", (foreign_tenant_id,))
