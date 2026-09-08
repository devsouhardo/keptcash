"""Planning pack §13: "that reconstruction is a test, not an aspiration." (#36)

One case, start to finish, through the REAL handlers with fake transports
(QBO, Gmail and Gemini are all `httpx.MockTransport`s; jobs flow through the
real queue via `worker.process_one`). The assertion phase then reads ONLY
`audit_log` + `agent_runs` and rebuilds the ordered history. No business
table is consulted after the pipeline has run: the two log tables are the
contract, and a step they cannot show is an instrumentation gap in the
responsible module, never a reason to relax this test.
"""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.auth import CurrentUser, current_user
from app.main import app
from app.migrate import run
from app.queue import enqueue
from app.tenancy import admin_connection, tenant_connection
from app.worker import process_one
from tests.fake_llm import Fake, gemini_response, install_fake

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

TODAY = datetime.now(UTC).date()
TOMORROW = TODAY + timedelta(days=1)
BALANCE_CENTS = 7_450_000  # $74,500.00
GMAIL_MESSAGE_ID = "gmail-msg-1"

# ---------------------------------------------------------------- fixtures


def _qbo_customer() -> dict[str, Any]:
    return {
        "Id": "customer-1",
        "DisplayName": "Acme Manufacturing",
        "SalesTermRef": {"value": "Net 30"},
        "PrimaryEmailAddr": {"Address": "ap@acme-manufacturing.example"},
    }


def _qbo_invoice() -> dict[str, Any]:
    # PO present, no bounce, no disputes, no payment history: no rule fires,
    # so diagnosis goes to the LLM half (the "fake LLM" step the issue names).
    return {
        "Id": "invoice-1",
        "CustomerRef": {"value": "customer-1"},
        "DocNumber": "INV-1001",
        "TotalAmt": "74500.00",
        "Balance": "74500.00",
        "TxnDate": (TODAY - timedelta(days=40)).isoformat(),
        "DueDate": (TODAY - timedelta(days=10)).isoformat(),
        "CustomField": [
            {"DefinitionId": "1", "Type": "StringType", "StringValue": "PO-7788"}
        ],
        "Status": "Overdue",
    }


def _qbo_payment() -> dict[str, Any]:
    # Paid on the promised date, which is strictly after the approval click,
    # so the attribution rule (engine/matching.py) counts it as recovered.
    return {
        "Id": "payment-1",
        "CustomerRef": {"value": "customer-1"},
        "TotalAmt": "74500.00",
        "TxnDate": TOMORROW.isoformat(),
        "Line": [
            {"Amount": "74500.00", "LinkedTxn": [{"TxnId": "invoice-1", "TxnType": "Invoice"}]}
        ],
    }


def _qbo_transport(state: dict[str, list[dict[str, Any]]]) -> httpx.MockTransport:
    def endpoint(request: httpx.Request) -> httpx.Response:
        query = request.url.params["query"]
        for entity in ("Customer", "Invoice", "Payment", "CreditMemo"):
            if f"from {entity}" in query:
                return httpx.Response(200, json={"QueryResponse": {entity: state.get(entity, [])}})
        raise AssertionError(f"unexpected QBO query: {query}")

    return httpx.MockTransport(endpoint)


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def _gmail_message(message_id: str, text: str) -> dict[str, Any]:
    return {
        "id": message_id,
        "threadId": GMAIL_MESSAGE_ID,
        "payload": {"mimeType": "text/plain", "headers": [], "body": {"data": _b64(text)}},
    }


def _gmail_thread(reply: str) -> httpx.MockTransport:
    def endpoint(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/gmail/v1/users/me/threads/{GMAIL_MESSAGE_ID}"
        return httpx.Response(
            200,
            json={
                "messages": [
                    _gmail_message(GMAIL_MESSAGE_ID, "(our own send)"),
                    _gmail_message("reply-1", reply),
                ]
            },
        )

    return httpx.MockTransport(endpoint)


def _token_blob(key: bytes, **extra: str) -> bytes:
    expires_at = datetime.now(UTC) + timedelta(hours=1)
    return Fernet(key).encrypt(
        json.dumps(
            {
                "access_token": "sandbox-access-token",
                "refresh_token": "sandbox-refresh-token",
                "token_type": "Bearer",
                "expires_at": expires_at.isoformat(),
                "refresh_token_expires_at": (expires_at + timedelta(days=30)).isoformat(),
                **extra,
            }
        ).encode()
    )


@dataclass(frozen=True)
class Tenant:
    tenant_id: UUID
    user_id: UUID


@pytest.fixture
def tenant(monkeypatch: pytest.MonkeyPatch) -> Iterator[Tenant]:
    run(DATABASE_URL)
    tenant_id, user_id, role_id = uuid4(), uuid4(), uuid4()
    key = Fernet.generate_key()
    monkeypatch.setenv("APP_ENCRYPTION_KEY", key.decode())
    monkeypatch.setenv("QBO_ENVIRONMENT", "sandbox")
    # retrieval (#62) is a logged no-op: its embedding call fails fast
    monkeypatch.setattr(
        "app.ai.retrieve._client",
        lambda: httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(500))),
    )

    with admin_connection() as conn:
        conn.execute(
            "insert into tenants (id, clerk_org_id, name) values (%s, %s, %s)",
            (tenant_id, f"org_{uuid4().hex}", "Reconstruction Tenant"),
        )
        conn.execute(
            "insert into roles (id, tenant_id, clerk_role, name, rank)"
            " values (%s, %s, 'org:staff', 'staff', 10)",
            (role_id, tenant_id),
        )
        conn.execute(
            "insert into users (id, tenant_id, clerk_user_id, email, role_id)"
            " values (%s, %s, %s, 'staff@dev.local', %s)",
            (user_id, tenant_id, f"user_{uuid4().hex}", role_id),
        )
        conn.execute(
            "insert into integrations (tenant_id, provider, oauth_tokens, status)"
            " values (%s, 'qbo', %s, 'connected'), (%s, 'gmail', %s, 'connected')",
            (
                tenant_id,
                _token_blob(key, realm_id="sandbox-realm-123"),
                tenant_id,
                _token_blob(key, scope="https://www.googleapis.com/auth/gmail.send"),
            ),
        )

    yield Tenant(tenant_id, user_id)

    with admin_connection() as conn:
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        for table in (
            "agent_actions",
            "agent_runs",
            "jobs",
            "promises_to_pay",
            "approvals",
            "collection_actions",
            "communications",
            "risk_scores",
            "documents",
            "payments",
            "collection_cases",
            "invoices",
            "contacts",
            "customers",
            "integrations",
            "users",
            "roles",
        ):
            conn.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))
        conn.execute("delete from tenants where id = %s", (tenant_id,))


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[Fake]:
    yield from install_fake(monkeypatch)


# ---------------------------------------------------------------- drivers


def _drain(tenant_id: UUID) -> None:
    """Run the real worker loop until the tenant's queue is empty; one
    transaction per job exactly like `worker.run_once`."""
    while True:
        with tenant_connection(tenant_id) as conn:
            if not process_one(conn):
                break
    with admin_connection() as conn:
        failed = conn.execute(
            "select kind, last_error from jobs where tenant_id = %s and last_error is not null",
            (tenant_id,),
        ).fetchall()
    assert failed == [], f"jobs failed while draining: {failed}"


def _enqueue_and_drain(tenant_id: UUID, kind: str) -> None:
    with tenant_connection(tenant_id) as conn:
        enqueue(conn, kind, {}, tenant_id)
    _drain(tenant_id)


@contextmanager
def _client(t: Tenant) -> Iterator[TestClient]:
    app.dependency_overrides[current_user] = lambda: CurrentUser(
        id=t.user_id,
        tenant_id=t.tenant_id,
        clerk_user_id="user_test",
        email="staff@dev.local",
        clerk_role="org:staff",
    )
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(current_user, None)


def _llm(payload: dict[str, Any]) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _r: gemini_response(json.dumps(payload))


DIAGNOSIS = {
    "blocker_type": "cashflow",
    "confidence": 0.9,
    "rationale": "Customer signals a cash squeeze.",
    "evidence_wanted": ["days_overdue"],
}
# Every number in the draft is a fact from the invoice row (grounding is real).
DRAFT = {
    "subject": "Invoice INV-1001",
    "body": (
        "Hi Acme Manufacturing,\n\nInvoice INV-1001 for $74,500.00 is past due. "
        "Could you share a date you can commit to?"
    ),
}
CLASSIFICATION = {
    "label": "PAYMENT_SCHEDULED",
    "confidence": 0.95,
    "extracted": {"promised_date": TOMORROW.isoformat(), "promised_amount_cents": BALANCE_CENTS},
}


# ---------------------------------------------------------------- reconstruction


@dataclass(frozen=True)
class Event:
    actor_type: str
    actor_id: UUID | None
    action: str
    entity_type: str
    entity_id: UUID
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    agent_run_id: UUID | None


def _history(tenant_id: UUID) -> tuple[list[Event], dict[UUID, str]]:
    """The two log tables and nothing else: audit events in order, and
    agent_run id → action so an `agent` actor can be tied to its run."""
    with admin_connection() as conn:
        rows = conn.execute(
            """
            select actor_type, actor_id, action, entity_type, entity_id, before, after,
                   agent_run_id
            from audit_log where tenant_id = %s order by at, id
            """,
            (tenant_id,),
        ).fetchall()
        runs = conn.execute(
            "select id, action from agent_runs where tenant_id = %s", (tenant_id,)
        ).fetchall()
    return [Event(*row) for row in rows], dict(runs)


def _transition(event: str) -> Callable[[Event], bool]:
    return lambda e: (e.after or {}).get("event") == event


def _after(key: str, value: object) -> Callable[[Event], bool]:
    return lambda e: (e.after or {}).get(key) == value


def test_case_lifecycle_reconstructs_from_audit_log_and_agent_runs(
    tenant: Tenant, fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = tenant.tenant_id
    _, responders = fake
    qbo_state: dict[str, list[dict[str, Any]]] = {
        "Customer": [_qbo_customer()],
        "Invoice": [_qbo_invoice()],
    }
    monkeypatch.setattr("app.connectors.qbo._http_transport", _qbo_transport(qbo_state))
    monkeypatch.setattr(
        "app.connectors.gmail_send._http_transport",
        httpx.MockTransport(
            lambda _r: httpx.Response(
                200, json={"id": GMAIL_MESSAGE_ID, "threadId": GMAIL_MESSAGE_ID}
            )
        ),
    )
    monkeypatch.setattr(
        "app.connectors.gmail_replies._http_transport",
        _gmail_thread(f"We scheduled payment of the full amount for {TOMORROW.isoformat()}."),
    )

    # --- the pipeline, through the real handlers -------------------------
    _enqueue_and_drain(tenant_id, "qbo_sync")  # sync fixture → customer, contact, invoice
    responders += [_llm(DIAGNOSIS), _llm(DRAFT)]
    _enqueue_and_drain(tenant_id, "open_cases")  # open → diagnose (LLM) → draft

    with admin_connection() as conn:  # setup only: the id the human clicks on
        row = conn.execute(
            "select id from collection_cases where tenant_id = %s", (tenant_id,)
        ).fetchone()
    assert row is not None
    case_id: UUID = row[0]
    with _client(tenant) as client:
        approved = client.post(f"/cases/{case_id}/approve-send", json={})
    assert approved.status_code == 200, approved.text
    _drain(tenant_id)  # send_email → mock Gmail

    responders.append(_llm(CLASSIFICATION))
    _enqueue_and_drain(tenant_id, "gmail_poll")  # reply → classify → route → promise

    qbo_state.update({"Customer": [], "Invoice": [], "Payment": [_qbo_payment()]})
    _enqueue_and_drain(tenant_id, "qbo_sync")  # payment fixture lands
    _enqueue_and_drain(tenant_id, "match_payments")  # match → PAID → CLOSED

    # --- reconstruction: audit_log + agent_runs ONLY from here on ----------
    events, runs = _history(tenant_id)

    def run_is(action: str) -> Callable[[Event], bool]:
        return lambda e: e.agent_run_id is not None and runs.get(e.agent_run_id) == action

    def approved_by_user(e: Event) -> bool:
        return e.actor_id == tenant.user_id and (e.after or {}).get("decision") == "approved"

    def classified_as_scheduled(e: Event) -> bool:
        return run_is("classify")(e) and _after("classification", "PAYMENT_SCHEDULED")(e)

    def paid_to_closed(e: Event) -> bool:
        return e.before == {"state": "PROMISE_TO_PAY"} and e.after == {
            "state": "CLOSED",
            "event": "PAID",
        }

    steps: list[tuple[str, str, str, Callable[[Event], bool]]] = [
        ("sync", "system", "qbo_synced", lambda e: (e.after or {})["counts"]["invoices"] == 1),
        ("open", "system", "case_opened", _after("state", "NEW")),
        ("open", "system", "case_transition", _transition("DIAGNOSED")),
        ("diagnose", "agent", "case_diagnosed", run_is("diagnose")),
        ("draft", "agent", "draft_created", run_is("draft")),
        ("draft", "agent", "case_transition", _transition("DRAFT_READY")),
        ("approve", "user", "approval_decided", approved_by_user),
        ("approve", "user", "case_transition", _transition("SENT")),
        ("send", "system", "email_sent", _after("gmail_message_id", GMAIL_MESSAGE_ID)),
        ("reply received", "system", "reply_ingested", _after("gmail_message_id", "reply-1")),
        ("classify", "agent", "reply_classified", classified_as_scheduled),
        ("classify", "system", "reply_routed", _after("action", "enqueue_record_promise")),
        # record_promise moves the case first, then audits the promise row.
        ("promise recorded", "system", "case_transition", _transition("REPLY_PROMISE")),
        ("promise recorded", "system", "promise_recorded", _after("amount_cents", BALANCE_CENTS)),
        ("payment matched", "system", "payment_matched", _after("amount_cents", BALANCE_CENTS)),
        ("payment matched", "system", "promise_kept", _after("status", "kept")),
        ("close", "system", "recovery_attributed", _after("recovered_cents", BALANCE_CENTS)),
        ("close", "system", "case_transition", paid_to_closed),
    ]

    # Every step, in this order, with this actor: the cursor only moves forward.
    cursor = 0
    for step, actor_type, action, check in steps:
        index = next(
            (
                i
                for i, e in enumerate(events[cursor:], start=cursor)
                if e.actor_type == actor_type and e.action == action and check(e)
            ),
            None,
        )
        seen = [(e.actor_type, e.action) for e in events[cursor:]]
        assert index is not None, (
            f"step {step!r} is missing from audit_log: no {actor_type} {action!r} event "
            f"after position {cursor} (seen: {seen})"
        )
        cursor = index + 1

    # The state chain is contiguous NEW → CLOSED with exactly the §10 events.
    transitions = [e for e in events if e.action == "case_transition" and e.entity_id == case_id]
    assert [t.after["event"] for t in transitions if t.after] == [
        "DIAGNOSED",
        "DRAFT_READY",
        "SENT",
        "REPLY_PROMISE",
        "PAID",
    ]
    assert transitions[0].before == {"state": "NEW"}
    for previous, current in zip(transitions, transitions[1:], strict=False):
        assert current.before == {"state": (previous.after or {})["state"]}

    # Every agent-actor event is backed by an agent_runs row; the three runs
    # are exactly the three LLM steps.
    assert all(e.agent_run_id in runs for e in events if e.actor_type == "agent")
    assert sorted(runs.values()) == ["classify", "diagnose", "draft"]

    # The recovered amount at close is derivable: the attribution event equals
    # the matched payment, and the human contact preceded the payment.
    matched = next(e for e in events if e.action == "payment_matched")
    recovered = next(e for e in events if e.action == "recovery_attributed")
    assert (recovered.after or {})["recovered_cents"] == (matched.after or {})["amount_cents"]
    assert events.index(next(e for e in events if e.action == "email_sent")) < events.index(matched)
