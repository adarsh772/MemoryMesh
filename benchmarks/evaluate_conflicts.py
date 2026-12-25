"""Labeled conflict benchmark for the deterministic rule engine.

Usage:
    uv run python -m benchmarks.evaluate_conflicts --threshold 0.90

The dataset is JSONL so it can be reviewed and extended without code changes.
A case labels ``class`` as the expected action (``defer`` for an ambiguity or a
fuzzy-attribute review). CI fails if overall or any per-class accuracy is below
the threshold.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.rules import FactView, evaluate

DEFAULT_DATASET = Path(__file__).with_name("conflict_dataset.jsonl")


@dataclass(frozen=True, slots=True)
class CaseResult:
    case_id: str
    expected: str
    predicted: str
    reason: str
    candidate_id: str | None = None

    @property
    def correct(self) -> bool:
        return self.expected == self.predicted


@dataclass(slots=True)
class BenchmarkReport:
    total: int
    correct: int
    per_class: dict[str, dict[str, float]] = field(default_factory=dict)
    failures: list[CaseResult] = field(default_factory=list)

    @property
    def accuracy(self) -> float:
        return 1.0 if self.total == 0 else self.correct / self.total


def _view(raw: dict[str, Any]) -> FactView:
    return FactView(
        id=uuid.UUID(str(raw["id"])),
        attribute=str(raw["attribute"]),
        value=raw.get("value"),
        context=dict(raw.get("context") or {}),
        observed_at=datetime.fromisoformat(str(raw["observed_at"]).replace("Z", "+00:00")),
        reliability=float(raw.get("reliability", 0.5)),
        status=str(raw.get("status", "active")),
    )


def evaluate_dataset(path: Path = DEFAULT_DATASET) -> BenchmarkReport:
    results: list[CaseResult] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:  # pragma: no cover - malformed dataset
            raise ValueError(f"{path}:{line_number}: invalid JSON") from exc
        expected = str(raw["class"])
        incoming = _view(raw["incoming"])
        candidates = [_view(item) for item in raw.get("candidates", [])]
        fuzzy = [_view(item) for item in raw.get("fuzzy", [])]
        outcome = evaluate(incoming, candidates, fuzzy)
        predicted = outcome.decision.action if outcome.decision is not None else "defer"
        reason = (
            outcome.decision.reason
            if outcome.decision is not None
            else outcome.ambiguity_reason
        )
        results.append(
            CaseResult(
                case_id=str(raw["id"]),
                expected=expected,
                predicted=predicted,
                reason=reason,
                candidate_id=(
                    str(outcome.decision.candidate_id)
                    if outcome.decision is not None and outcome.decision.candidate_id
                    else (
                        str(outcome.ambiguous_candidate_id)
                        if outcome.ambiguous_candidate_id
                        else None
                    )
                ),
            )
        )

    per_class: dict[str, dict[str, float]] = {}
    for result in results:
        bucket = per_class.setdefault(
            result.expected, {"total": 0.0, "correct": 0.0, "accuracy": 0.0}
        )
        bucket["total"] += 1
        if result.correct:
            bucket["correct"] += 1
    for bucket in per_class.values():
        bucket["accuracy"] = bucket["correct"] / bucket["total"]

    correct = sum(1 for result in results if result.correct)
    return BenchmarkReport(
        total=len(results),
        correct=correct,
        per_class=per_class,
        failures=[result for result in results if not result.correct],
    )


def _print_report(report: BenchmarkReport, threshold: float) -> None:
    print(f"conflict benchmark: {report.correct}/{report.total} = {report.accuracy:.1%}")
    print(f"threshold: {threshold:.1%}")
    print("class         correct/total   accuracy")
    for name in sorted(report.per_class):
        bucket = report.per_class[name]
        print(
            f"{name:<12} {int(bucket['correct']):>5}/{int(bucket['total']):<5} "
            f"{bucket['accuracy']:>9.1%}"
        )
    if report.failures:
        print("\nfailures:")
        for failure in report.failures:
            print(
                f"  {failure.case_id}: expected={failure.expected} "
                f"predicted={failure.predicted} reason={failure.reason}"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--threshold", type=float, default=0.90)
    parser.add_argument("--json", action="store_true", help="emit a machine-readable report")
    args = parser.parse_args(argv)

    report = evaluate_dataset(args.dataset)
    failures = report.accuracy < args.threshold
    for name, bucket in report.per_class.items():
        if bucket["accuracy"] < args.threshold:
            failures = True
            print(
                f"class {name!r} below threshold: {bucket['accuracy']:.1%}",
                file=sys.stderr,
            )

    if args.json:
        print(
            json.dumps(
                {
                    "total": report.total,
                    "correct": report.correct,
                    "accuracy": report.accuracy,
                    "per_class": report.per_class,
                    "failures": [
                        {
                            "id": item.case_id,
                            "expected": item.expected,
                            "predicted": item.predicted,
                            "reason": item.reason,
                        }
                        for item in report.failures
                    ],
                },
                indent=2,
            )
        )
    else:
        _print_report(report, args.threshold)

    if failures:
        print("benchmark failed", file=sys.stderr)
        return 1
    print("benchmark passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
