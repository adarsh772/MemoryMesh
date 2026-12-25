"""CI gate for the labeled conflict benchmark (overall and per-class >= 90%)."""

from __future__ import annotations

from benchmarks.evaluate_conflicts import DEFAULT_DATASET, evaluate_dataset


def test_conflict_benchmark_meets_threshold() -> None:
    report = evaluate_dataset(DEFAULT_DATASET)

    assert report.total >= 30
    assert report.accuracy >= 0.90
    for name, bucket in report.per_class.items():
        assert bucket["total"] >= 3, f"class {name!r} needs more cases"
        assert bucket["accuracy"] >= 0.90, f"class {name!r} below 90%"
    assert report.failures == []
