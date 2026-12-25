"""Deterministic contradiction rules.

The engine is pure: it receives immutable views and returns a disposition or an
ambiguity for the classifier. Database writes happen in ``resolver``.

Rule order (docs/AGENTS.md):
1. source below the reliability floor -> reject;
2. no existing fact -> accept;
3. fuzzy attribute match -> human review;
4. different context -> coexist;
5. same value -> merge provenance;
6. newer and equally/higher trusted -> replace;
7. older -> historical;
8. otherwise ambiguous (newer but less trusted, or timestamp tie).
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

RuleAction = Literal[
    "accept", "merge", "replace", "historical", "coexist", "reject", "defer"
]


def canonical_value(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


@dataclass(frozen=True, slots=True)
class FactView:
    id: uuid.UUID
    attribute: str
    value: Any
    context: dict[str, Any]
    observed_at: datetime
    reliability: float
    status: str = "active"


@dataclass(frozen=True, slots=True)
class RuleDecision:
    action: RuleAction
    reason: str
    candidate_id: uuid.UUID | None = None
    method: str = "rule"
    model: str | None = None


@dataclass(frozen=True, slots=True)
class RuleOutcome:
    """A deterministic decision, or ``None`` plus the pair to classify."""

    decision: RuleDecision | None
    ambiguous_candidate_id: uuid.UUID | None = None
    ambiguity_reason: str = ""


def context_signature(context: dict[str, Any]) -> tuple[str | None, str | None]:
    """Only the documented isolation keys define a context.

    Other metadata in ``context`` must not force facts to coexist.
    """
    env = context.get("env", context.get("environment"))
    region = context.get("region")
    return (
        None if env is None else str(env),
        None if region is None else str(region),
    )


def best_candidate(
    incoming: FactView, candidates: list[FactView]
) -> FactView | None:
    """The candidate a review or classifier should compare against."""
    if not candidates:
        return None
    matching = [
        candidate
        for candidate in candidates
        if context_signature(candidate.context) == context_signature(incoming.context)
    ]
    pool = matching or candidates
    return max(
        pool,
        key=lambda candidate: (
            candidate.status == "active",
            candidate.observed_at,
            str(candidate.id),
        ),
    )


def evaluate(
    incoming: FactView,
    candidates: list[FactView],
    fuzzy_candidates: list[FactView] | None = None,
    *,
    low_reliability_threshold: float = 0.2,
) -> RuleOutcome:
    fuzzy = fuzzy_candidates or []

    if incoming.reliability < low_reliability_threshold:
        rejected_candidate = best_candidate(incoming, candidates)
        return RuleOutcome(
            RuleDecision(
                action="reject",
                reason=(
                    "source reliability "
                    f"{incoming.reliability:.3f} is below the acceptance floor "
                    f"{low_reliability_threshold:.3f}"
                ),
                candidate_id=rejected_candidate.id if rejected_candidate else None,
            )
        )

    if not candidates and not fuzzy:
        return RuleOutcome(
            RuleDecision(
                action="accept",
                reason="no existing fact for this entity and attribute",
            )
        )

    if not candidates and fuzzy:
        fuzzy_candidate = fuzzy[0]
        return RuleOutcome(
            RuleDecision(
                action="defer",
                reason=(
                    "fuzzy attribute match requires human review "
                    f"(candidate fact {fuzzy_candidate.id})"
                ),
                candidate_id=fuzzy_candidate.id,
            )
        )

    matching = [
        candidate
        for candidate in candidates
        if context_signature(candidate.context) == context_signature(incoming.context)
    ]
    if not matching:
        existing_candidate = best_candidate(incoming, candidates)
        assert existing_candidate is not None
        return RuleOutcome(
            RuleDecision(
                action="coexist",
                reason=(
                    "different context "
                    f"{context_signature(incoming.context)} vs "
                    f"{context_signature(existing_candidate.context)}; both can be true"
                ),
                candidate_id=existing_candidate.id,
            )
        )

    duplicates = [
        candidate
        for candidate in matching
        if canonical_value(candidate.value) == canonical_value(incoming.value)
    ]
    if duplicates:
        survivor = max(
            duplicates,
            key=lambda item: (
                item.status == "active",
                item.observed_at,
                str(item.id),
            ),
        )
        return RuleOutcome(
            RuleDecision(
                action="merge",
                reason=(
                    "duplicate value; provenance merged into fact "
                    f"{survivor.id}"
                ),
                candidate_id=survivor.id,
            )
        )

    latest = max(
        matching,
        key=lambda item: (
            item.status == "active",
            item.observed_at,
            str(item.id),
        ),
    )

    if incoming.observed_at > latest.observed_at:
        if incoming.reliability >= latest.reliability:
            return RuleOutcome(
                RuleDecision(
                    action="replace",
                    reason=(
                        "newer observation with equal or higher source reliability "
                        f"({incoming.reliability:.3f} >= {latest.reliability:.3f}); "
                        f"closing fact {latest.id}"
                    ),
                    candidate_id=latest.id,
                )
            )
        return RuleOutcome(
            None,
            ambiguous_candidate_id=latest.id,
            ambiguity_reason=(
                "newer observation but lower source reliability "
                f"({incoming.reliability:.3f} < {latest.reliability:.3f})"
            ),
        )

    if incoming.observed_at == latest.observed_at:
        return RuleOutcome(
            None,
            ambiguous_candidate_id=latest.id,
            ambiguity_reason="conflicting values share the same observation time",
        )

    return RuleOutcome(
        RuleDecision(
            action="historical",
            reason=(
                "observation is older than current fact "
                f"{latest.id} ({incoming.observed_at.isoformat()} <= "
                f"{latest.observed_at.isoformat()}); retained as historical"
            ),
            candidate_id=latest.id,
        )
    )
