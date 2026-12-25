"""Entity timeline and fact explanation endpoints.

Both endpoints are tenant-scoped, read-only, and explain decisions from the
append-only audit tables; neither calls an LLM.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import Principal, get_session, require_scope
from app.api.schemas import (
    ConfidenceBreakdown,
    DecisionRead,
    EntityHistory,
    FactExplanation,
    HistoryFact,
    RelationRead,
)
from app.api.serializers import (
    decision_read,
    entity_read,
    fact_summary,
    provenance_read,
    relation_read,
    source_read,
)
from app.core.config import Settings
from app.core.retrieval import AmbiguousEntityError, resolve_entity
from app.core.scoring import compute_confidence, corroboration_score, recency_score
from app.db.models import Decision, Entity, Fact, FactProvenance, Relation, Source

router = APIRouter(tags=["history"])

CONFIDENCE_WEIGHTS = {"source_reliability": 0.5, "recency": 0.3, "corroboration": 0.2}


async def _decisions(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    fact_ids: set[uuid.UUID],
) -> dict[uuid.UUID, list[DecisionRead]]:
    grouped: dict[uuid.UUID, list[DecisionRead]] = defaultdict(list)
    if not fact_ids:
        return grouped
    rows = await session.execute(
        select(Decision)
        .where(Decision.tenant_id == tenant_id, Decision.fact_id.in_(fact_ids))
        .order_by(Decision.created_at, Decision.id)
    )
    for decision in rows.scalars():
        grouped[decision.fact_id].append(decision_read(decision))
    return grouped


async def _relations(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    fact_ids: set[uuid.UUID],
) -> dict[uuid.UUID, list[RelationRead]]:
    grouped: dict[uuid.UUID, list[RelationRead]] = defaultdict(list)
    if not fact_ids:
        return grouped
    rows = await session.execute(
        select(Relation)
        .where(
            Relation.tenant_id == tenant_id,
            or_(Relation.from_fact_id.in_(fact_ids), Relation.to_fact_id.in_(fact_ids)),
        )
        .order_by(Relation.created_at, Relation.id)
    )
    for edge in rows.scalars():
        if edge.from_fact_id in fact_ids:
            grouped[edge.from_fact_id].append(
                relation_read(
                    edge,
                    direction="outgoing",
                    other_fact_id=edge.to_fact_id,
                )
            )
        if edge.to_fact_id in fact_ids:
            grouped[edge.to_fact_id].append(
                relation_read(
                    edge,
                    direction="incoming",
                    other_fact_id=edge.from_fact_id,
                )
            )
    return grouped


@router.get(
    "/v1/entities/{entity}/history",
    response_model=EntityHistory,
    summary="Full fact timeline with decisions and relations",
)
async def entity_history(
    entity: str,
    request: Request,
    attribute: str | None = Query(default=None, min_length=1, max_length=256),
    entity_type: str | None = Query(default=None, min_length=1, max_length=128),
    principal: Principal = Depends(require_scope("read")),
    session: AsyncSession = Depends(get_session),
) -> EntityHistory:
    try:
        found = await resolve_entity(
            session,
            tenant_id=principal.tenant_id,
            identifier=entity,
            entity_type=entity_type,
        )
    except AmbiguousEntityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from None
    if found is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="entity not found"
        )

    filters = [Fact.tenant_id == principal.tenant_id, Fact.entity_id == found.id]
    if attribute is not None:
        filters.append(Fact.attribute == attribute)
    facts = list(
        (
            await session.execute(
                select(Fact)
                .where(*filters)
                .order_by(Fact.attribute, Fact.valid_from, Fact.id)
            )
        ).scalars()
    )
    fact_ids = {fact.id for fact in facts}
    decisions = await _decisions(
        session, tenant_id=principal.tenant_id, fact_ids=fact_ids
    )
    relations = await _relations(
        session, tenant_id=principal.tenant_id, fact_ids=fact_ids
    )
    items = [
        HistoryFact(
            **fact_summary(fact).model_dump(),
            decisions=decisions.get(fact.id, []),
            relations=relations.get(fact.id, []),
        )
        for fact in facts
    ]
    return EntityHistory(entity=entity_read(found), facts=items, total=len(items))


@router.get(
    "/v1/facts/{fact_id}/explain",
    response_model=FactExplanation,
    summary="Explain one fact's decisions, provenance, and confidence",
)
async def explain_fact(
    fact_id: uuid.UUID,
    request: Request,
    principal: Principal = Depends(require_scope("read")),
    session: AsyncSession = Depends(get_session),
) -> FactExplanation:
    settings: Settings = request.app.state.settings
    fact = await session.scalar(
        select(Fact).where(
            Fact.tenant_id == principal.tenant_id,
            Fact.id == fact_id,
        )
    )
    if fact is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="fact not found")

    entity = await session.scalar(
        select(Entity).where(
            Entity.tenant_id == principal.tenant_id,
            Entity.id == fact.entity_id,
        )
    )
    if entity is None:  # pragma: no cover - FK + RLS make this unreachable
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="entity not found"
        )

    decisions = list(
        (
            await session.execute(
                select(Decision)
                .where(
                    Decision.tenant_id == principal.tenant_id,
                    Decision.fact_id == fact.id,
                )
                .order_by(Decision.created_at, Decision.id)
            )
        ).scalars()
    )
    provenance = list(
        (
            await session.execute(
                select(FactProvenance)
                .where(
                    FactProvenance.tenant_id == principal.tenant_id,
                    FactProvenance.fact_id == fact.id,
                )
                .order_by(FactProvenance.created_at, FactProvenance.id)
            )
        ).scalars()
    )
    edges = list(
        (
            await session.execute(
                select(Relation)
                .where(
                    Relation.tenant_id == principal.tenant_id,
                    or_(
                        Relation.from_fact_id == fact.id,
                        Relation.to_fact_id == fact.id,
                    ),
                )
                .order_by(Relation.created_at, Relation.id)
            )
        ).scalars()
    )
    relations: list[RelationRead] = []
    for edge in edges:
        if edge.from_fact_id == fact.id:
            relations.append(
                relation_read(
                    edge, direction="outgoing", other_fact_id=edge.to_fact_id
                )
            )
        else:
            relations.append(
                relation_read(
                    edge, direction="incoming", other_fact_id=edge.from_fact_id
                )
            )

    source = None
    source_reliability = settings.default_source_reliability
    if fact.source_id is not None:
        source = await session.scalar(
            select(Source).where(
                Source.tenant_id == principal.tenant_id,
                Source.id == fact.source_id,
            )
        )
        if source is not None:
            source_reliability = float(source.reliability)

    now = datetime.now(UTC)
    corroborations = max(1, len(provenance))
    recency = recency_score(
        fact.valid_from,
        now=now,
        half_life_days=settings.recency_half_life_days,
    )
    corroboration = corroboration_score(corroborations)
    computed = compute_confidence(
        source_reliability=source_reliability,
        observed_at=fact.valid_from,
        corroborations=corroborations,
        now=now,
        half_life_days=settings.recency_half_life_days,
    )

    return FactExplanation(
        fact=fact_summary(fact),
        entity=entity_read(entity),
        decisions=[decision_read(row) for row in decisions],
        provenance=[provenance_read(row) for row in provenance],
        relations=relations,
        source=source_read(source) if source is not None else None,
        confidence=ConfidenceBreakdown(
            stored=float(fact.confidence),
            computed=float(computed),
            source_reliability=source_reliability,
            recency=recency,
            corroboration=corroboration,
            corroborations=corroborations,
            weights=CONFIDENCE_WEIGHTS,
        ),
    )
