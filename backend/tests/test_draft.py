"""Draft generation pipeline (#51). Fake transport; the grounding checker is real.

Reuses `Scenario` from test_diagnose. Each test sets the case's blocker (the
diagnosis half already ran) and drives the `draft_email` handler.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from app.engine.diagnose import BLOCKER_TYPES
from app.engine.draft import draft_email, format_usd
from app.queue import Job
from app.tenancy import admin_connection, tenant_connection
from app.worker import HANDLERS
from tests.fake_llm import Fake, gemini_response, install_fake
from tests.test_diagnose import Scenario, pytestmark  # noqa: F401


def _message(text: str) -> httpx.Response:
    return gemini_response(text, tokens_in=900, tokens_out=150)


TODAY = datetime.now(UTC).date()


def _draft(subject: str, body: str) -> str:
    return json.dumps({"subject": subject, "body": body})


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[Fake]:
    monkeypatch.setenv("LLM_MODEL_DRAFT", "gemini-3.8-flash")
    yield from install_fake(monkeypatch)


@pytest.fixture
def scenario() -> Iterator[Scenario]:
    s = Scenario()
    yield s
    with admin_connection() as conn:
        for table in ("agent_actions", "communications"):
            conn.execute(f"delete from {table} where tenant_id = %s", (s.tenant_id,))
        conn.execute("alter table audit_log disable trigger audit_log_append_only")
        try:
            conn.execute("delete from audit_log where tenant_id = %s", (s.tenant_id,))
        finally:
            conn.execute("alter table audit_log enable trigger audit_log_append_only")
        conn.execute("delete from agent_runs where tenant_id = %s", (s.tenant_id,))
    s.cleanup()


class Diagnosed:
    """A DIAGNOSING case with a blocker already written, plus its facts."""

    def __init__(self, s: Scenario, blocker: str = "forgetfulness", days_overdue: int = 30) -> None:
        self.invoice_id = s.invoice(days_overdue=days_overdue)
        self.case_id = s.case(self.invoice_id)
        with admin_connection() as conn:
            conn.execute(
                "update collection_cases set blocker_type = %s, blocker_confidence = 0.8"
                " where id = %s",
                (blocker, self.case_id),
            )
            row = conn.execute(
                "select number from invoices where id = %s", (self.invoice_id,)
            ).fetchone()
        assert row is not None
        self.number: str = row[0]
        self.due = (TODAY - timedelta(days=days_overdue)).isoformat()
        self.days_overdue = days_overdue

    def good_body(self) -> str:
        return (
            f"Hi Acme Co,\n\nInvoice {self.number} for $500.00 was due on {self.due} and is "
            f"{self.days_overdue} days overdue. Could you confirm when it will be paid?\n"
        )


def _run(s: Scenario, case_id: UUID) -> None:
    job = Job(
        id=uuid4(),
        tenant_id=s.tenant_id,
        kind="draft_email",
        payload={"case_id": str(case_id)},
        run_at=datetime.now(UTC),
        claimed_at=None,
        finished_at=None,
        attempts=1,
        last_error=None,
        status="running",
    )
    with tenant_connection(s.tenant_id) as conn:
        draft_email(conn, job)


def _communications(case_id: UUID) -> list[tuple[Any, ...]]:
    with admin_connection() as conn:
        return conn.execute(
            "select direction, draft_body, sent_body from communications where case_id = %s",
            (case_id,),
        ).fetchall()


def _runs(case_id: UUID) -> list[tuple[Any, ...]]:
    with admin_connection() as conn:
        return conn.execute(
            "select action, model, prompt_version, tokens_in, tokens_out, external_result"
            " from agent_runs where case_id = %s order by started_at",
            (case_id,),
        ).fetchall()


def _body(request: httpx.Request) -> dict[str, Any]:
    return json.loads(request.content)


def _system(request: httpx.Request) -> str:
    return "".join(p["text"] for p in _body(request)["systemInstruction"]["parts"])


def _user(request: httpx.Request) -> str:
    return "".join(p["text"] for c in _body(request)["contents"] for p in c["parts"])


def test_registered_handler() -> None:
    assert HANDLERS["draft_email"] is draft_email


def test_format_usd_is_the_one_money_formatter() -> None:
    assert format_usd(7_450_000) == "$74,500.00"
    assert format_usd(5) == "$0.05"


@pytest.mark.parametrize("blocker", BLOCKER_TYPES)
def test_per_blocker_template_section_is_selected(
    scenario: Scenario, fake: Fake, blocker: str
) -> None:
    requests, responders = fake
    d = Diagnosed(scenario, blocker=blocker)
    responders.append(lambda _r: _message(_draft(f"Invoice {d.number}", d.good_body())))

    _run(scenario, d.case_id)

    system = _system(requests[0])
    assert f"## {blocker}" in system
    for other in BLOCKER_TYPES:
        if other != blocker:
            assert f"## {other}" not in system
    # Tone constraints and the v1 no-money-movement rule travel with every section.
    assert "payment link" in system.lower() and "discount" in system.lower()


def test_facts_are_injected_verbatim_into_the_prompt(scenario: Scenario, fake: Fake) -> None:
    requests, responders = fake
    d = Diagnosed(scenario)
    responders.append(lambda _r: _message(_draft("Re", d.good_body())))

    _run(scenario, d.case_id)

    user = _user(requests[0])
    for fact in (d.number, "$500.00", d.due, str(d.days_overdue), "Acme Co", "forgetfulness"):
        assert fact in user
    assert "/models/gemini-3.8-flash:generateContent" in str(requests[0].url)
    assert _body(requests[0])["generationConfig"]["responseMimeType"] == "application/json"


def test_grounded_draft_reaches_awaiting_approval(scenario: Scenario, fake: Fake) -> None:
    _, responders = fake
    d = Diagnosed(scenario)
    responders.append(lambda _r: _message(_draft(f"Invoice {d.number} overdue", d.good_body())))

    _run(scenario, d.case_id)

    assert scenario.case_row(d.case_id)[0] == "AWAITING_APPROVAL"
    ((direction, draft_body, sent_body),) = _communications(d.case_id)
    assert direction == "outbound"
    assert draft_body.startswith(f"Subject: Invoice {d.number} overdue\n\n")
    assert d.good_body() in draft_body
    assert sent_body is None
    ((action, model, prompt_version, tokens_in, tokens_out, result),) = _runs(d.case_id)
    assert (action, model, prompt_version) == ("draft", "gemini-3.8-flash", "draft_v1")
    assert (tokens_in, tokens_out) == (900, 150)
    assert result["violations"] == []


def test_ungrounded_draft_is_retried_with_violations_then_escalated(
    scenario: Scenario, fake: Fake
) -> None:
    requests, responders = fake
    d = Diagnosed(scenario)
    bad = d.good_body().replace("$500.00", "$650.00") + "A 5% late fee applies.\n"
    responders.append(lambda _r: _message(_draft("Overdue", bad)))
    responders.append(lambda _r: _message(_draft("Overdue", bad)))

    _run(scenario, d.case_id)

    assert len(requests) == 2
    retry_prompt = _user(requests[1])
    assert "$650.00" in retry_prompt and "5%" in retry_prompt  # violations fed back
    assert scenario.case_row(d.case_id)[0] == "HUMAN_REVIEW"
    assert _communications(d.case_id) == []
    ((action, _, _, tokens_in, _, result),) = _runs(d.case_id)
    assert action == "escalate"
    assert tokens_in == 1800
    assert [v["token"] for v in result["violations"]] == ["$650.00", "5%"]
    with admin_connection() as conn:
        audit_actions = conn.execute(
            "select action from audit_log where entity_id = %s order by id", (d.case_id,)
        ).fetchall()
    assert ("draft_rejected",) in audit_actions
    assert audit_actions[-1] == ("case_transition",)


def test_retry_can_recover(scenario: Scenario, fake: Fake) -> None:
    requests, responders = fake
    d = Diagnosed(scenario)
    responders.append(lambda _r: _message(_draft("Overdue", d.good_body().replace("30", "31"))))
    responders.append(lambda _r: _message(_draft("Overdue", d.good_body())))

    _run(scenario, d.case_id)

    assert len(requests) == 2
    assert scenario.case_row(d.case_id)[0] == "AWAITING_APPROVAL"
    assert len(_communications(d.case_id)) == 1


def test_case_without_a_blocker_or_not_diagnosing_is_left_alone(
    scenario: Scenario, fake: Fake
) -> None:
    requests, _ = fake
    undiagnosed = scenario.case(scenario.invoice(days_overdue=10))

    _run(scenario, undiagnosed)

    assert requests == []
    assert scenario.case_row(undiagnosed)[0] == "DIAGNOSING"
