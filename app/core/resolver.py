"""Apply a resolved contradiction in one tenant-scoped transaction.

Every path writes exactly one decision audit row and leaves the fact history
append-only: conflicting rows are closed with ``valid_to``, never modified in
value. Resolution is serialized per tenant+entity+attribute by a transaction
advisory lock, so concurrent workers produce the same state as a serial run.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.metrics import record_decision
from app.core.rules import RuleDecision
from app.core.scoring import compute_confidence
from app.db.models import (
    HUMAN_CONFLICT_ACTIONS,
    Conflict,
    Decision,
    Fact,
    FactProvenance,
    Relation,
    Source,
)


class ResolutionError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class AppliedDecision:
    action: str
    status: str
    candidate_id: uuid.UUID | None
    conflict_id: uuid.UUID | None
    method: str = "rule"


def advisory_lock_key(
    tenant_id: uuid.UUID, entity_id: uuid.UUID, attribute: str
) -> int:
    digest = hashlib.sha256(
        f"{tenant_id}:{entity_id}:{attribute}".encode()
    ).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


async def acquire_entity_lock(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    entity_id: uuid.UUID,
    attribute: str,
) -> None:
    """Transaction-scoped lock; released automatically on commit/rollback."""
    await session.execute(
        select(func.pg_advisory_xact_lock(advisory_lock_key(tenant_id, entity_id, attribute)))
    )


async def _source_reliability(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    source_id: uuid.UUID | None,
    default: float,
) -> float:
    if source_id is None:
        return default
    value = await session.scalar(
        select(Source.reliability).where(
            Source.tenant_id == tenant_id, Source.id == source_id
        )
    )
    return default if value is None else float(value)


async def _provenance_count(
    session: AsyncSession, *, tenant_id: uuid.UUID, fact_id: uuid.UUID
) -> int:
    count = await session.scalar(
        select(func.count())
        .select_from(FactProvenance)
        .where(
            FactProvenance.tenant_id == tenant_id,
            FactProvenance.fact_id == fact_id,
        )
    )
    return int(count or 0)


def _add_provenance(
    session: AsyncSession,
    *,
    target: Fact,
    contributing: Fact,
    method: str,
    confidence: float,
) -> None:
    session.add(
        FactProvenance(
            tenant_id=target.tenant_id,
            fact_id=target.id,
            contributing_fact_id=(
                None if contributing.id == target.id else contributing.id
            ),
            source_id=contributing.source_id,
            asserted_by=contributing.asserted_by,
            observed_at=contributing.valid_from,
            method=method,
            confidence=Decimal(str(round(max(0.0, min(1.0, confidence)), 3))),
        )
    )


async def _ensure_own_provenance(
    session: AsyncSession,
    *,
    fact: Fact,
    method: str,
    confidence: float,
) -> None:
    if await _provenance_count(session, tenant_id=fact.tenant_id, fact_id=fact.id) == 0:
        _add_provenance(
            session,
            target=fact,
            contributing=fact,
            method=method,
            confidence=confidence,
        )
        await session.flush()


async def _recompute_confidence(
    session: AsyncSession,
    *,
    fact: Fact,
    settings: Settings,
    now: datetime,
) -> None:
    count = await _provenance_count(
        session, tenant_id=fact.tenant_id, fact_id=fact.id
    )
    reliability = await _source_reliability(
        session,
        tenant_id=fact.tenant_id,
        source_id=fact.source_id,
        default=settings.default_source_reliability,
    )
    fact.confidence = compute_confidence(
        source_reliability=reliability,
        observed_at=fact.valid_from,
        corroborations=max(1, count),
        now=now,
        half_life_days=settings.recency_half_life_days,
    )


async def _ensure_relation(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    from_fact_id: uuid.UUID,
    to_fact_id: uuid.UUID,
    relation_type: str,
) -> None:
    if from_fact_id == to_fact_id:
        return
    exists = await session.scalar(
        select(Relation.id).where(
            Relation.tenant_id == tenant_id,
            Relation.from_fact_id == from_fact_id,
            Relation.to_fact_id == to_fact_id,
            Relation.type == relation_type,
        )
    )
    if exists is None:
        session.add(
            Relation(
                tenant_id=tenant_id,
                from_fact_id=from_fact_id,
                to_fact_id=to_fact_id,
                type=relation_type,
            )
        )


async def _open_conflict(
    session: AsyncSession,
    *,
    fact: Fact,
    decision: RuleDecision,
) -> uuid.UUID:
    existing = await session.scalar(
        select(Conflict).where(
            Conflict.tenant_id == fact.tenant_id,
            Conflict.incoming_fact_id == fact.id,
        )
    )
    if existing is not None:
        return existing.id
    conflict = Conflict(
        tenant_id=fact.tenant_id,
        entity_id=fact.entity_id,
        attribute=fact.attribute,
        incoming_fact_id=fact.id,
        existing_fact_id=decision.candidate_id,
        status="open",
        reason=decision.reason,
        method=decision.method,
        model=decision.model,
    )
    session.add(conflict)
    await session.flush()
    return conflict.id


def _close(candidate: Fact, *, at: datetime) -> None:
    if candidate.valid_to is not None:
        return
    candidate.valid_to = max(candidate.valid_from, at)
    candidate.status = "historical"
    candidate.version += 1


async def apply_decision(
    session: AsyncSession,
    *,
    fact: Fact,
    decision: RuleDecision,
    settings: Settings,
    extractor_method: str,
    extractor_confidence: float,
    now: datetime | None = None,
) -> AppliedDecision:
    """Persist one disposition. The caller owns commit and cache invalidation."""
    reference = now or datetime.now(UTC)
    candidate: Fact | None = None
    if decision.candidate_id is not None and decision.candidate_id != fact.id:
        candidate = await session.get(
            Fact, decision.candidate_id, with_for_update=True
        )

    # The submitted assertion is always retained, whether accepted or not.
    await _ensure_own_provenance(
        session,
        fact=fact,
        method=extractor_method,
        confidence=extractor_confidence,
    )

    conflict_id: uuid.UUID | None = None

    if decision.action == "accept":
        fact.status = "active"
        fact.valid_to = None

    elif decision.action == "merge":
        if candidate is None or candidate.valid_to is not None:
            fact.status = "active"
            fact.valid_to = None
        else:
            _add_provenance(
                session,
                target=candidate,
                contributing=fact,
                method=extractor_method,
                confidence=extractor_confidence,
            )
            await session.flush()
            candidate.version += 1
            await _recompute_confidence(
                session, fact=candidate, settings=settings, now=reference
            )
            fact.status = "historical"
            fact.valid_to = max(fact.valid_from, reference)

    elif decision.action == "replace":
        if candidate is not None:
            _close(candidate, at=fact.valid_from)
            await _ensure_relation(
                session,
                tenant_id=fact.tenant_id,
                from_fact_id=fact.id,
                to_fact_id=candidate.id,
                relation_type="supersedes",
            )
        fact.status = "active"
        fact.valid_to = None

    elif decision.action == "historical":
        fact.status = "historical"
        fact.valid_to = max(
            fact.valid_from,
            candidate.valid_from if candidate is not None else reference,
        )
        if candidate is not None:
            await _ensure_relation(
                session,
                tenant_id=fact.tenant_id,
                from_fact_id=candidate.id,
                to_fact_id=fact.id,
                relation_type="supersedes",
            )

    elif decision.action == "coexist":
        fact.status = "active"
        fact.valid_to = None
        if candidate is not None:
            await _ensure_relation(
                session,
                tenant_id=fact.tenant_id,
                from_fact_id=fact.id,
                to_fact_id=candidate.id,
                relation_type="contradicts",
            )

    elif decision.action == "reject":
        fact.status = "rejected"
        fact.valid_to = None

    elif decision.action == "defer":
        fact.status = "disputed"
        fact.valid_to = None
        if candidate is not None:
            await _ensure_relation(
                session,
                tenant_id=fact.tenant_id,
                from_fact_id=fact.id,
                to_fact_id=candidate.id,
                relation_type="contradicts",
            )
        conflict_id = await _open_conflict(session, fact=fact, decision=decision)

    else:  # pragma: no cover - database constraint catches this too
        raise ResolutionError(f"unsupported decision action {decision.action!r}")

    await _recompute_confidence(session, fact=fact, settings=settings, now=reference)
    # Every disposition changes status/confidence/window. Bump the optimistic
    # version once so the read-cache signature also detects pending -> active.
    fact.version += 1
    session.add(
        Decision(
            tenant_id=fact.tenant_id,
            fact_id=fact.id,
            action=decision.action,
            reason=decision.reason,
            method=decision.method,
            model=decision.model,
        )
    )
    await session.flush()
    record_decision(decision.action, decision.method)
    return AppliedDecision(
        action=decision.action,
        status=fact.status,
        candidate_id=candidate.id if candidate is not None else None,
        conflict_id=conflict_id,
        method=decision.method,
    )


async def resolve_conflict(
    session: AsyncSession,
    *,
    conflict: Conflict,
    action: str,
    reason: str,
    resolved_by: uuid.UUID | None,
    settings: Settings,
    now: datetime | None = None,
) -> AppliedDecision:
    """Apply a human override and mark the review item resolved."""
    if action not in HUMAN_CONFLICT_ACTIONS:
        raise ResolutionError(f"unsupported human action {action!r}")
    if conflict.status != "open":
        raise ResolutionError("conflict is already resolved")

    reference = now or datetime.now(UTC)
    await acquire_entity_lock(
        session,
        tenant_id=conflict.tenant_id,
        entity_id=conflict.entity_id,
        attribute=conflict.attribute,
    )

    incoming = await session.get(
        Fact, conflict.incoming_fact_id, with_for_update=True
    )
    if incoming is None:
        raise ResolutionError("incoming fact not found")

    existing = None
    if conflict.existing_fact_id is not None:
        existing = await session.get(
            Fact, conflict.existing_fact_id, with_for_update=True
        )
    if action in {"replace", "coexist"} and existing is not None:
        if existing.status not in {"active", "disputed"} or existing.valid_to is not None:
            raise ResolutionError(
                "conflict is stale: the compared fact is no longer current; "
                "reject the incoming fact or review a newer conflict"
            )

    decision = RuleDecision(
        action=action,  # type: ignore[arg-type]
        reason=f"human override: {reason}",
        candidate_id=conflict.existing_fact_id,
        method="human",
    )
    applied = await apply_decision(
        session,
        fact=incoming,
        decision=decision,
        settings=settings,
        extractor_method="human",
        extractor_confidence=float(incoming.confidence),
        now=reference,
    )

    conflict.status = "resolved"
    conflict.resolution = action
    conflict.reason = f"{conflict.reason} | human: {reason}"
    conflict.method = "human"
    conflict.model = None
    conflict.resolved_by = resolved_by
    conflict.resolved_at = reference
    await session.flush()
    return applied
