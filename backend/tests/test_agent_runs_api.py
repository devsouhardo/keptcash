"""TDD coverage for the read-only agent activity API (issue #65 deviation).

`GET /agent-runs?case_id=` exists so the case screen can show what the agent
did without leaking how it thought: only the whitelisted summary fields and the
tool step trace are returned — never prompt bodies, tool inputs, rationale or
`external_result`. Database-backed (RLS is the point), so it skips without
Postgres like the other API modules.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app.auth import CurrentUser, current_user
from app.main import app
from app.migrate import run
from app.tenancy import admin_connection

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://app:app@localhost:5433/keptcash")

RUN_FIELDS = {
    "id",
    "model",
    "prompt_version",
    "action",
    "confidence",
    "tokens_in",
    "tokens_out",
    "cost_estimate_cents",
    "human_intervened",
    "started_at",
    "finished_at",
    "actions",
}
ACTION_FIELDS = {"seq", "tool", "output_summary"}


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


def _seed_tenant(conn: psycopg.Connection[Any]) -> tuple[UUID, UUID]:
    tenant_id, role_id, user_id = uuid4(), uuid4(), uuid4()
    conn.execute(
        "insert into tenants (id, clerk_org_id, name) values (%s, %s, %s)",
        (tenant_id, f"org_{uuid4().hex}", "Agent Runs Tenant"),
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
        (user_id, tenant_id, f"user_{uuid4().hex}", f"{uuid4().hex}@dev.local", role_id),
    )
    return tenant_id, user_id


def _seed_case_with_run(conn: psycopg.Connection[Any], tenant_id: UUID) -> tuple[UUID, UUID]:
    customer_id, invoice_id, case_id, run_id = uuid4(), uuid4(), uuid4(), uuid4()
    conn.execute(
        """
        insert into customers (id, tenant_id, qbo_id, name, synced_at)
        values (%s, %s, %s, 'Acme', now())
        """,
        (customer_id, tenant_id, f"c_{uuid4().hex}"),
    )
    conn.execute(
        """
        insert into invoices (id, tenant_id, customer_id, qbo_id, number, amount_cents,
                              balance_cents, issued_date, due_date, status, synced_at)
        values (%s, %s, %s, %s, 'INV-1', 10000, 10000, current_date - 40, current_date - 10,
                'Open', now())
        """,
        (invoice_id, tenant_id, customer_id, f"i_{uuid4().hex}"),
    )
    conn.execute(
        "insert into collection_cases (id, tenant_id, invoice_id) values (%s, %s, %s)",
        (case_id, tenant_id, invoice_id),
    )
    conn.execute(
        """
        insert into agent_runs (id, tenant_id, case_id, trigger, model, prompt_version,
                                tokens_in, tokens_out, cost_estimate_cents, action, confidence,
                                external_result, finished_at)
        values (%s, %s, %s, 'schedule', 'gemini-2.5-flash', 'diagnose-v1', 120, 30, 2,
                'diagnose', 0.87, %s, now())
        """,
        (run_id, tenant_id, case_id, Jsonb({"rationale": "NEVER-SHOWN"})),
    )
    conn.execute(
        """
        insert into agent_actions (tenant_id, agent_run_id, seq, tool, input, output_summary)
        values (%s, %s, 1, 'get_invoice', %s, %s),
               (%s, %s, 2, 'get_customer', %s, %s)
        """,
        (
            tenant_id,
            run_id,
            Jsonb({"prompt": "NEVER-SHOWN"}),
            Jsonb({"number": "INV-1"}),
            tenant_id,
            run_id,
            Jsonb({"prompt": "NEVER-SHOWN"}),
            Jsonb({"name": "Acme"}),
        ),
    )
    return case_id, run_id


@pytest.fixture
def seeded() -> Iterator[dict[str, Any]]:
    run(DATABASE_URL)
    with admin_connection() as conn:
        tenant_a, user_a = _seed_tenant(conn)
        tenant_b, user_b = _seed_tenant(conn)
        case_id, run_id = _seed_case_with_run(conn, tenant_a)
    yield {
        "tenant_a": tenant_a,
        "user_a": user_a,
        "tenant_b": tenant_b,
        "user_b": user_b,
        "case_id": case_id,
        "run_id": run_id,
    }
    with admin_connection() as conn:
        for tenant_id in (tenant_a, tenant_b):
            for table in (
                "agent_actions",
                "agent_runs",
                "collection_cases",
                "invoices",
                "customers",
                "users",
                "roles",
            ):
                conn.execute(f"delete from {table} where tenant_id = %s", (tenant_id,))  # noqa: S608
            conn.execute("delete from tenants where id = %s", (tenant_id,))


def _get(tenant_id: UUID, user_id: UUID, query: str):
    app.dependency_overrides[current_user] = lambda: CurrentUser(
        id=user_id,
        tenant_id=tenant_id,
        clerk_user_id="u",
        email="u@dev.local",
        clerk_role="org:staff",
    )
    try:
        return TestClient(app).get(f"/agent-runs?{query}")
    finally:
        app.dependency_overrides.pop(current_user, None)


def test_returns_only_whitelisted_fields_with_step_trace(seeded: dict[str, Any]) -> None:
    response = _get(seeded["tenant_a"], seeded["user_a"], f"case_id={seeded['case_id']}")
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 1
    run_row = items[0]
    assert set(run_row) == RUN_FIELDS
    assert run_row["id"] == str(seeded["run_id"])
    assert run_row["model"] == "gemini-2.5-flash"
    assert run_row["confidence"] == pytest.approx(0.87)
    assert run_row["human_intervened"] is False
    assert [a["seq"] for a in run_row["actions"]] == [1, 2]
    assert all(set(a) == ACTION_FIELDS for a in run_row["actions"])
    assert run_row["actions"][0]["output_summary"] == {"number": "INV-1"}
    assert "NEVER-SHOWN" not in response.text


def test_other_tenant_sees_nothing_and_case_id_is_required(seeded: dict[str, Any]) -> None:
    foreign = _get(seeded["tenant_b"], seeded["user_b"], f"case_id={seeded['case_id']}")
    assert foreign.status_code == 200
    assert foreign.json() == {"items": []}
    assert _get(seeded["tenant_a"], seeded["user_a"], "").status_code == 422
