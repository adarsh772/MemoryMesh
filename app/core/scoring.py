"""Provenance-aware confidence scoring.

Score = 0.50 * source reliability
      + 0.30 * recency
      + 0.20 * corroboration

Recency halves every ``half_life_days``; corroboration approaches 1 as
independent provenance records accumulate. The extractor's own confidence is
stored on the provenance row but does not drive the deterministic score.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def recency_score(
    observed_at: datetime, *, now: datetime | None = None, half_life_days: float = 180.0
) -> float:
    if half_life_days <= 0:
        return 1.0
    reference = now or datetime.now(UTC)
    if observed_at.tzinfo is None:
        observed_at = observed_at.replace(tzinfo=UTC)
    age_days = max(0.0, (reference - observed_at).total_seconds() / 86400.0)
    return 0.5 ** (age_days / half_life_days)


def corroboration_score(count: int) -> float:
    return 1.0 - 0.5 ** max(0, count - 1)


def compute_confidence(
    *,
    source_reliability: float,
    observed_at: datetime,
    corroborations: int,
    now: datetime | None = None,
    half_life_days: float = 180.0,
) -> Decimal:
    score = (
        0.50 * clamp(source_reliability)
        + 0.30 * recency_score(observed_at, now=now, half_life_days=half_life_days)
        + 0.20 * corroboration_score(corroborations)
    )
    return Decimal(str(round(clamp(score), 3)))
