"""Provenance and confidence scoring."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.core.scoring import (
    clamp,
    compute_confidence,
    corroboration_score,
    recency_score,
)

NOW = datetime(2026, 6, 1, tzinfo=UTC)


def test_clamp_bounds() -> None:
    assert clamp(-1) == 0.0
    assert clamp(2) == 1.0
    assert clamp(0.4) == 0.4


def test_recency_halves_after_one_half_life() -> None:
    old = NOW - timedelta(days=180)
    assert recency_score(old, now=NOW, half_life_days=180) == pytest.approx(0.5)
    fresh = recency_score(NOW, now=NOW, half_life_days=180)
    assert fresh == pytest.approx(1.0)
    assert recency_score(NOW - timedelta(days=10_000), now=NOW) < 0.01


def test_recency_never_negative_for_future_timestamps() -> None:
    future = NOW + timedelta(days=10)
    assert recency_score(future, now=NOW) == pytest.approx(1.0)


def test_corroboration_grows_with_independence() -> None:
    assert corroboration_score(0) == 0.0
    assert corroboration_score(1) == 0.0
    assert corroboration_score(2) == pytest.approx(0.5)
    assert corroboration_score(3) == pytest.approx(0.75)
    assert 0.99 < corroboration_score(10) <= 1.0


def test_confidence_uses_documented_weights() -> None:
    score = compute_confidence(
        source_reliability=1.0,
        observed_at=NOW,
        corroborations=2,
        now=NOW,
    )
    # 0.5*1.0 + 0.3*1.0 + 0.2*0.5 = 0.9
    assert score == Decimal("0.900")


def test_confidence_is_bounded_and_rounded() -> None:
    score = compute_confidence(
        source_reliability=1.0,
        observed_at=NOW + timedelta(days=1),
        corroborations=100,
        now=NOW,
    )
    assert score == Decimal("1.000")
    low = compute_confidence(
        source_reliability=0.0,
        observed_at=NOW - timedelta(days=100_000),
        corroborations=0,
        now=NOW,
    )
    assert low == Decimal("0.000")


def test_more_reliable_and_corroborated_scores_higher() -> None:
    weak = compute_confidence(
        source_reliability=0.2, observed_at=NOW, corroborations=1, now=NOW
    )
    strong = compute_confidence(
        source_reliability=0.9, observed_at=NOW, corroborations=3, now=NOW
    )
    assert strong > weak
