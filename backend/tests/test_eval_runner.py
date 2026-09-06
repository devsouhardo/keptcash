"""Eval runner gate logic (#66). Fake transport only; the live run is
`doppler run -- uv run python -m evals.run all`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.ai.classify import CLASSIFICATION_LABELS
from app.engine.diagnose import BLOCKER_TYPES
from evals import run
from tests.fake_llm import Fake, Responder, gemini_response, install_fake

EVALS_DIR = Path(run.__file__).parent


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[Fake]:
    yield from install_fake(monkeypatch)


def _reply(text: str) -> Responder:
    return lambda _request: gemini_response(text)


def _label(label: str) -> Responder:
    return _reply(json.dumps({"label": label, "confidence": 0.9, "extracted": {}}))


def _blocker(blocker: str, confidence: float = 0.9) -> Responder:
    return _reply(
        json.dumps(
            {
                "blocker_type": blocker,
                "confidence": confidence,
                "rationale": "test",
                "evidence_wanted": ["days_overdue"],
            }
        )
    )


def _cls(id: str, label: str) -> dict[str, Any]:
    return {"id": id, "text": f"reply {id}", "label": label}


def _user_text(request: httpx.Request) -> str:
    body = json.loads(request.content)
    return "\n".join(p["text"] for c in body["contents"] for p in c["parts"])


# ---------------------------------------------------------------- classification


def test_classification_accuracy_per_label_and_money_gate(fake: Fake) -> None:
    requests, responders = fake
    cases = [
        _cls("c1", "PAYMENT_CONFIRMED"),
        _cls("c2", "PAYMENT_CONFIRMED"),
        _cls("c3", "DISPUTE"),
        _cls("c4", "REFUSAL_TO_PAY"),
        _cls("c5", "OUT_OF_OFFICE"),
        _cls("c6", "UNKNOWN"),
    ]
    responders += [
        _label("PAYMENT_CONFIRMED"),
        _label("PAYMENT_SCHEDULED"),  # miss on a money label
        _label("DISPUTE"),
        _label("REFUSAL_TO_PAY"),
        _label("GENERAL_QUERY"),  # miss on a non-money label: does not touch the gate
        _label("UNKNOWN"),
    ]

    report = run.evaluate_classification(cases)

    assert report["per_label"]["PAYMENT_CONFIRMED"] == {
        "correct": 1,
        "total": 2,
        "accuracy": 0.5,
    }
    assert report["per_label"]["OUT_OF_OFFICE"]["accuracy"] == 0.0
    assert report["per_label"]["PAYMENT_PROBLEM"] == {"correct": 0, "total": 0, "accuracy": None}
    assert report["money_accuracy"] == 0.75  # 3 of 4 money-label cases
    assert report["failures"] == [
        {"id": "c2", "expected": "PAYMENT_CONFIRMED", "got": "PAYMENT_SCHEDULED"},
        {"id": "c5", "expected": "OUT_OF_OFFICE", "got": "GENERAL_QUERY"},
    ]
    # The runner sends the app's own prompt: customer text is quoted as data.
    assert "<untrusted_customer_content>" in _user_text(requests[0])
    assert "reply c1" in _user_text(requests[0])

    assert run.gate({"classification": report, "diagnosis": None}, baseline=None) == [
        "money-relevant classification accuracy 75.0% < 95%"
    ]


def test_money_gate_passes_at_95(fake: Fake) -> None:
    _, responders = fake
    cases = [_cls(f"c{i}", "DISPUTE") for i in range(20)]
    responders += [_label("DISPUTE")] * 19 + [_label("GENERAL_QUERY")]
    report = run.evaluate_classification(cases)
    assert report["money_accuracy"] == 0.95
    assert run.gate({"classification": report, "diagnosis": None}, baseline=None) == []


def test_schema_failure_counts_as_unknown(fake: Fake) -> None:
    _, responders = fake
    responders += [_reply("not json")] * 2  # the app retries once, then UNKNOWN
    report = run.evaluate_classification([_cls("c1", "DISPUTE")])
    assert report["failures"] == [{"id": "c1", "expected": "DISPUTE", "got": "UNKNOWN"}]


# ---------------------------------------------------------------- diagnosis


def _diag(id: str, expected: str, **features: Any) -> dict[str, Any]:
    base = {
        "po_reference_missing": False,
        "days_overdue": 45,
        "bounced_contact_id": None,
        "dispute_count": 0,
        "open_disputes": 0,
        "avg_payment_delay_days": None,
        "paid_invoice_count": 0,
    }
    return {
        "id": id,
        "features": {**base, **features},
        "communications": ["Our AP system is down until the 20th."],
        "expected": expected,
    }


def test_diagnosis_rules_first_then_llm(fake: Fake) -> None:
    requests, responders = fake
    cases = [
        _diag("d1", "missing_po", po_reference_missing=True),  # rule; no LLM call
        _diag("d2", "cashflow"),  # LLM
        _diag("d3", "approval_stuck"),  # LLM, wrong answer
        _diag("d4", "cashflow"),  # LLM, below the confidence floor -> escalate
    ]
    responders += [_blocker("cashflow"), _blocker("cashflow"), _blocker("cashflow", 0.3)]

    report = run.evaluate_diagnosis(cases)

    assert report["cases"] == {
        "d1": {"expected": "missing_po", "got": "missing_po", "passed": True},
        "d2": {"expected": "cashflow", "got": "cashflow", "passed": True},
        "d3": {"expected": "approval_stuck", "got": "cashflow", "passed": False},
        "d4": {"expected": "cashflow", "got": "escalate", "passed": False},
    }
    assert len(requests) == 3
    user = _user_text(requests[0])
    assert "- days_overdue: 45" in user
    assert "<untrusted_customer_content>" in user


def test_baseline_regression_fires(fake: Fake) -> None:
    _, responders = fake
    cases = [_diag("d1", "cashflow"), _diag("d2", "cashflow")]
    responders += [_blocker("forgetfulness"), _blocker("forgetfulness")]
    report = run.evaluate_diagnosis(cases)
    baseline = {
        "diagnosis": {
            "cases": {
                "d1": {"expected": "cashflow", "got": "cashflow", "passed": True},
                "d2": {"expected": "cashflow", "got": "approval_stuck", "passed": False},
            }
        }
    }
    # d1 regressed; d2 already failed in the baseline so it is not a regression.
    assert run.gate({"classification": None, "diagnosis": report}, baseline=baseline) == [
        "diagnosis regression vs baseline: d1"
    ]
    assert run.gate({"classification": None, "diagnosis": report}, baseline=None) == []


# ---------------------------------------------------------------- datasets + results file


def test_datasets_are_well_formed() -> None:
    cls = run.load_jsonl(EVALS_DIR / "classification.jsonl")
    assert len(cls) >= 55
    assert len({c["id"] for c in cls}) == len(cls)
    assert {c["label"] for c in cls} == set(CLASSIFICATION_LABELS)
    assert all(c["text"].strip() for c in cls)

    diag = run.load_jsonl(EVALS_DIR / "diagnosis.jsonl")
    assert len(diag) >= 35
    assert len({c["id"] for c in diag}) == len(diag)
    assert {c["expected"] for c in diag} == set(BLOCKER_TYPES)


def test_dataset_rule_cases_never_reach_the_model(fake: Fake) -> None:
    rule_cases = [
        c for c in run.load_jsonl(EVALS_DIR / "diagnosis.jsonl") if c["id"].startswith("rule-")
    ]
    assert len(rule_cases) >= 10
    report = run.evaluate_diagnosis(rule_cases)  # no responders queued: any LLM call raises
    assert report["passed"] == report["total"] == len(rule_cases)


def test_results_file_schema(fake: Fake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, responders = fake
    monkeypatch.setattr(run, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(run, "BASELINE", tmp_path / "missing-baseline.json")
    monkeypatch.setattr(
        run,
        "load_jsonl",
        lambda path: (
            [_cls("c1", "DISPUTE")]
            if path.name == "classification.jsonl"
            else [_diag("d1", "cashflow")]
        ),
    )
    responders += [_label("DISPUTE"), _blocker("cashflow")]

    assert run.main(["all"]) == 0

    (written,) = tmp_path.glob("*.json")
    report = json.loads(written.read_text())
    assert set(report) == {"date", "models", "classification", "diagnosis", "gate"}
    assert written.name == f"{report['date']}.json"
    assert set(report["models"]) == {"CLASSIFY", "DIAGNOSIS"}
    assert set(report["classification"]) == {"per_label", "money_accuracy", "failures"}
    assert set(report["classification"]["per_label"]) == set(CLASSIFICATION_LABELS)
    assert set(report["diagnosis"]) == {"cases", "passed", "total"}
    assert report["diagnosis"] == {
        "cases": {"d1": {"expected": "cashflow", "got": "cashflow", "passed": True}},
        "passed": 1,
        "total": 1,
    }
    assert report["gate"] == {"passed": True, "reasons": []}


def test_main_exits_nonzero_on_red_gate(
    fake: Fake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, responders = fake
    monkeypatch.setattr(run, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(run, "load_jsonl", lambda path: [_cls("c1", "DISPUTE")])
    responders += [_label("UNKNOWN")]
    assert run.main(["classification"]) == 1
    (written,) = tmp_path.glob("*.json")
    report = json.loads(written.read_text())
    assert report["diagnosis"] is None
    assert report["gate"]["passed"] is False
