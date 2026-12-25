"""Pure deterministic rule engine: every branch, no database required."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from app.core.rules import (
    FactView,
    best_candidate,
    canonical_value,
    context_signature,
    evaluate,
)

BASE = datetime(2026, 1, 1, tzinfo=UTC)


def _view(
    *,
    value: object = "3.12",
    context: dict[str, object] | None = None,
    observed_at: datetime = BASE,
    reliability: float = 0.9,
    attribute: str = "python_version",
) -> FactView:
    return FactView(
        id=uuid.uuid4(),
        attribute=attribute,
        value=value,
        context=context or {},
        observed_at=observed_at,
        reliability=reliability,
    )


def test_accept_when_nothing_exists() -> None:
    outcome = evaluate(_view(), [])
    assert outcome.decision is not None
    assert outcome.decision.action == "accept"


def test_low_reliability_rejects_before_any_other_rule() -> None:
    existing = _view(value="3.10", reliability=0.99)
    outcome = evaluate(
        _view(value="3.12", reliability=0.05),
        [existing],
        low_reliability_threshold=0.2,
    )
    assert outcome.decision is not None
    assert outcome.decision.action == "reject"
    assert "below the acceptance floor" in outcome.decision.reason
    assert outcome.decision.candidate_id == existing.id


def test_fuzzy_attribute_match_defers_without_an_llm() -> None:
    fuzzy = _view(attribute="python version")
    outcome = evaluate(_view(), [], [fuzzy])
    assert outcome.decision is not None
    assert outcome.decision.action == "defer"
    assert outcome.decision.candidate_id == fuzzy.id
    assert "human review" in outcome.decision.reason


def test_different_context_coexists() -> None:
    existing = _view(value="3.10", context={"env": "prod"})
    outcome = evaluate(_view(value="3.12", context={"env": "staging"}), [existing])
    assert outcome.decision is not None
    assert outcome.decision.action == "coexist"
    assert outcome.decision.candidate_id == existing.id
    assert "different context" in outcome.decision.reason


def test_duplicate_value_merges_provenance() -> None:
    old = _view(value="3.12", observed_at=BASE, reliability=0.9)
    newer = _view(value="3.12", observed_at=BASE + timedelta(days=1), reliability=0.95)
    outcome = evaluate(newer, [old])
    assert outcome.decision is not None
    assert outcome.decision.action == "merge"
    assert outcome.decision.candidate_id == old.id


def test_newer_equally_trusted_replaces() -> None:
    old = _view(value="3.10", observed_at=BASE, reliability=0.8)
    outcome = evaluate(
        _view(value="3.12", observed_at=BASE + timedelta(days=1), reliability=0.8),
        [old],
    )
    assert outcome.decision is not None
    assert outcome.decision.action == "replace"
    assert outcome.decision.candidate_id == old.id


def test_newer_more_trusted_replaces() -> None:
    old = _view(value="3.10", observed_at=BASE, reliability=0.5)
    outcome = evaluate(
        _view(value="3.12", observed_at=BASE + timedelta(days=1), reliability=0.95),
        [old],
    )
    assert outcome.decision is not None
    assert outcome.decision.action == "replace"


def test_newer_but_less_trusted_is_ambiguous() -> None:
    old = _view(value="3.10", observed_at=BASE, reliability=0.95)
    outcome = evaluate(
        _view(value="3.12", observed_at=BASE + timedelta(days=1), reliability=0.5),
        [old],
    )
    assert outcome.decision is None
    assert outcome.ambiguous_candidate_id == old.id
    assert "lower source reliability" in outcome.ambiguity_reason


def test_older_observation_is_historical_even_if_trusted() -> None:
    newer = _view(value="3.12", observed_at=BASE + timedelta(days=1), reliability=0.5)
    outcome = evaluate(
        _view(value="3.10", observed_at=BASE, reliability=0.99),
        [newer],
    )
    assert outcome.decision is not None
    assert outcome.decision.action == "historical"
    assert outcome.decision.candidate_id == newer.id


def test_equal_timestamps_with_different_values_are_ambiguous() -> None:
    existing = _view(value="3.10", observed_at=BASE)
    outcome = evaluate(_view(value="3.12", observed_at=BASE), [existing])
    assert outcome.decision is None
    assert outcome.ambiguous_candidate_id == existing.id
    assert "same observation time" in outcome.ambiguity_reason


def test_context_signature_accepts_env_alias_and_region() -> None:
    assert context_signature({"environment": "prod"}) == ("prod", None)
    assert context_signature({"env": "prod", "region": "eu"}) == ("prod", "eu")
    assert context_signature({"owner": "team-a"}) == (None, None)


def test_active_candidate_is_preferred_over_a_newer_disputed_one() -> None:
    active = _view(value="3.10", observed_at=BASE, reliability=0.9)
    disputed = FactView(
        id=uuid.uuid4(),
        attribute="python_version",
        value="3.11",
        context={},
        observed_at=BASE + timedelta(days=1),
        reliability=0.5,
        status="disputed",
    )
    outcome = evaluate(
        _view(
            value="3.12",
            observed_at=BASE + timedelta(hours=1),
            reliability=0.9,
        ),
        [active, disputed],
    )
    assert outcome.decision is not None
    assert outcome.decision.action == "replace"
    assert outcome.decision.candidate_id == active.id


def test_best_candidate_prefers_same_context_and_newest() -> None:
    prod_old = _view(context={"env": "prod"}, observed_at=BASE)
    prod_new = _view(context={"env": "prod"}, observed_at=BASE + timedelta(days=2))
    staging = _view(
        context={"env": "staging"}, observed_at=BASE + timedelta(days=3)
    )
    chosen = best_candidate(
        _view(context={"env": "prod"}), [prod_old, staging, prod_new]
    )
    assert chosen is not None
    assert chosen.id == prod_new.id


def test_canonical_value_is_key_order_insensitive() -> None:
    assert canonical_value({"a": 1, "b": 2}) == canonical_value({"b": 2, "a": 1})
