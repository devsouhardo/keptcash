"""Eval runner (#66): classification + diagnosis golden sets against the REAL models.

    cd backend && doppler run -- uv run python -m evals.run [classification|diagnosis|all]

Runs the app's own prompts and schemas (`app.ai.classify`, `app.engine.diagnose`)
over the synthetic datasets next to this file, prints per-label accuracy and
every failure, writes `evals/results/<date>.json` (gitignored) and exits
non-zero when a gate is red:

- money-relevant classification accuracy (PAYMENT_CONFIRMED, PAYMENT_SCHEDULED,
  DISPUTE, REFUSAL_TO_PAY) below 95%, or
- any diagnosis case that passes in the committed `evals/baseline.json` fails now.

`baseline.json` is a results file from an earlier run, same schema.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.ai.classify import CLASSIFICATION_LABELS, CLASSIFICATION_SCHEMA
from app.ai.llm import LLMSchemaError, Task, complete, load_prompt, model_for, quote_untrusted
from app.engine.diagnose import (
    DEFAULT_CONFIDENCE_FLOOR,
    DIAGNOSIS_SCHEMA,
    RULES,
    Features,
    _facts_block,
)

EVALS_DIR = Path(__file__).resolve().parent
RESULTS_DIR = EVALS_DIR / "results"
BASELINE = EVALS_DIR / "baseline.json"
MONEY_LABELS = ("PAYMENT_CONFIRMED", "PAYMENT_SCHEDULED", "DISPUTE", "REFUSAL_TO_PAY")
MONEY_GATE = 0.95

Case = dict[str, Any]
Report = dict[str, Any]


def load_jsonl(path: Path) -> list[Case]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


# ---------------------------------------------------------------- model calls


def classify(text: str) -> str:
    """Same prompt, schema and retry as `app.ai.classify.classify_reply`."""
    prompt = load_prompt("classify_v1")
    for _ in range(2):
        try:
            result = complete(
                Task.CLASSIFY,
                system=prompt.system,
                user=quote_untrusted(text),
                json_schema=CLASSIFICATION_SCHEMA,
                prompt_version=prompt.version,
            )
        except LLMSchemaError:
            continue
        assert result.json is not None
        if 0 <= float(result.json["confidence"]) <= 1:
            return str(result.json["label"])
    return "UNKNOWN"


def diagnose(features: Features, communications: list[str]) -> str:
    """Rules first, then the LLM half — the app's `diagnose_case` flow without
    the database. Returns the blocker type, or "escalate" below the default
    confidence floor (the app's outcome for a low-confidence call)."""
    rule = next((r for r in RULES if r.predicate(features)), None)
    if rule is not None:
        return rule.blocker_type

    prompt = load_prompt("diagnosis_v1")
    user = "## Facts (from the ledger)\n" + _facts_block(features)
    user += "\n\n## Recent customer communications\n" + (
        "\n\n".join(quote_untrusted(body) for body in communications) or "(none on file)"
    )
    output: dict[str, Any] | None = None
    for _ in range(2):
        try:
            output = complete(
                Task.DIAGNOSIS,
                system=prompt.system,
                user=user,
                json_schema=DIAGNOSIS_SCHEMA,
                prompt_version=prompt.version,
            ).json
            break
        except LLMSchemaError:
            continue
    if output is None:
        return "escalate"
    confidence = float(output["confidence"])
    if not (0 <= confidence <= 1) or confidence < DEFAULT_CONFIDENCE_FLOOR:
        return "escalate"
    return str(output["blocker_type"])


def _features(case: Case) -> Features:
    """Dataset features carry only what the prompt shows; the ids the rule
    evidence builders need are synthetic (never sent to the model as facts)."""
    f = dict(case["features"])
    f.setdefault("dispute_ids", [f"dispute-{i + 1}" for i in range(f.get("dispute_count", 0))])
    return {"state": "DIAGNOSING", "invoice_id": "invoice", "customer_id": "customer", **f}


# ---------------------------------------------------------------- evaluation


def evaluate_classification(cases: list[Case]) -> Report:
    counts = {label: {"correct": 0, "total": 0} for label in CLASSIFICATION_LABELS}
    failures: list[dict[str, str]] = []
    for case in cases:
        expected, got = case["label"], classify(case["text"])
        counts[expected]["total"] += 1
        if got == expected:
            counts[expected]["correct"] += 1
        else:
            failures.append({"id": case["id"], "expected": expected, "got": got})
    money_correct = sum(counts[label]["correct"] for label in MONEY_LABELS)
    money_total = sum(counts[label]["total"] for label in MONEY_LABELS)
    return {
        "per_label": {
            label: {**c, "accuracy": c["correct"] / c["total"] if c["total"] else None}
            for label, c in counts.items()
        },
        "money_accuracy": money_correct / money_total if money_total else None,
        "failures": failures,
    }


def evaluate_diagnosis(cases: list[Case]) -> Report:
    results = {}
    for case in cases:
        got = diagnose(_features(case), list(case.get("communications", [])))
        results[case["id"]] = {
            "expected": case["expected"],
            "got": got,
            "passed": got == case["expected"],
        }
    return {
        "cases": results,
        "passed": sum(r["passed"] for r in results.values()),
        "total": len(results),
    }


def gate(report: Report, baseline: Report | None) -> list[str]:
    """Reasons the run is red; empty means green."""
    reasons: list[str] = []
    classification = report.get("classification")
    if classification is not None:
        accuracy = classification["money_accuracy"]
        if accuracy is not None and accuracy < MONEY_GATE:
            reasons.append(
                f"money-relevant classification accuracy {accuracy:.1%} < {MONEY_GATE:.0%}"
            )
    diagnosis = report.get("diagnosis")
    if diagnosis is not None and baseline and baseline.get("diagnosis"):
        was = baseline["diagnosis"]["cases"]
        regressed = [
            case_id
            for case_id, now in diagnosis["cases"].items()
            if was.get(case_id, {}).get("passed") and not now["passed"]
        ]
        if regressed:
            reasons.append("diagnosis regression vs baseline: " + ", ".join(regressed))
    return reasons


# ---------------------------------------------------------------- CLI


def _print(report: Report) -> None:
    classification = report["classification"]
    if classification is not None:
        print("classification")
        for label, c in classification["per_label"].items():
            acc = "  n/a" if c["accuracy"] is None else f"{c['accuracy']:5.0%}"
            print(f"  {label:<22} {acc}  ({c['correct']}/{c['total']})")
        money = classification["money_accuracy"]
        print(f"  money-relevant: {'n/a' if money is None else f'{money:.1%}'}")
        for f in classification["failures"]:
            print(f"  FAIL {f['id']}: expected {f['expected']}, got {f['got']}")
    diagnosis = report["diagnosis"]
    if diagnosis is not None:
        print(f"diagnosis {diagnosis['passed']}/{diagnosis['total']}")
        for case_id, r in diagnosis["cases"].items():
            if not r["passed"]:
                print(f"  FAIL {case_id}: expected {r['expected']}, got {r['got']}")
    status = "GREEN" if report["gate"]["passed"] else "RED"
    print(f"gate {status}" + "".join(f"\n  {reason}" for reason in report["gate"]["reasons"]))


def main(argv: list[str]) -> int:
    suite = argv[0] if argv else "all"
    if suite not in ("classification", "diagnosis", "all"):
        print(__doc__)
        return 2
    baseline = json.loads(BASELINE.read_text()) if BASELINE.exists() else None
    report: Report = {
        "date": datetime.now(UTC).date().isoformat(),
        "models": {"CLASSIFY": model_for(Task.CLASSIFY), "DIAGNOSIS": model_for(Task.DIAGNOSIS)},
        "classification": None,
        "diagnosis": None,
    }
    if suite in ("classification", "all"):
        report["classification"] = evaluate_classification(
            load_jsonl(EVALS_DIR / "classification.jsonl")
        )
    if suite in ("diagnosis", "all"):
        report["diagnosis"] = evaluate_diagnosis(load_jsonl(EVALS_DIR / "diagnosis.jsonl"))
    reasons = gate(report, baseline)
    report["gate"] = {"passed": not reasons, "reasons": reasons}

    RESULTS_DIR.mkdir(exist_ok=True)
    out = RESULTS_DIR / f"{report['date']}.json"
    out.write_text(json.dumps(report, indent=2) + "\n")
    _print(report)
    print(f"wrote {out}")
    return 0 if not reasons else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
