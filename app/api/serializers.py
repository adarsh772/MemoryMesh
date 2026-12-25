"""Small model-to-schema adapters shared by the read endpoints."""

from __future__ import annotations

import uuid
from typing import Literal

from app.api.schemas import (
    DecisionRead,
    EntityRead,
    FactSummary,
    ProvenanceRead,
    RelationRead,
    SourceRead,
)
from app.db.models import Decision, Entity, Fact, FactProvenance, Relation, Source


def fact_summary(fact: Fact) -> FactSummary:
    return FactSummary(
        id=fact.id,
        entity_id=fact.entity_id,
        attribute=fact.attribute,
        value=fact.value,
        context=fact.context,
        status=fact.status,
        confidence=float(fact.confidence),
        observed_at=fact.valid_from,
        valid_to=fact.valid_to,
        source_id=fact.source_id,
        asserted_by=fact.asserted_by,
    )


def entity_read(entity: Entity) -> EntityRead:
    return EntityRead(
        id=entity.id,
        type=entity.type,
        name=entity.name,
        external_ref=entity.external_ref,
        created_at=entity.created_at,
    )


def decision_read(decision: Decision) -> DecisionRead:
    return DecisionRead(
        id=decision.id,
        action=decision.action,
        reason=decision.reason,
        method=decision.method,
        model=decision.model,
        created_at=decision.created_at,
    )


def provenance_read(row: FactProvenance) -> ProvenanceRead:
    return ProvenanceRead(
        id=row.id,
        fact_id=row.fact_id,
        contributing_fact_id=row.contributing_fact_id,
        source_id=row.source_id,
        asserted_by=row.asserted_by,
        observed_at=row.observed_at,
        method=row.method,
        confidence=float(row.confidence),
        created_at=row.created_at,
    )


def source_read(source: Source) -> SourceRead:
    return SourceRead(
        id=source.id,
        name=source.name,
        type=source.type,
        reliability=float(source.reliability),
    )


def relation_read(
    edge: Relation,
    *,
    direction: Literal["outgoing", "incoming"],
    other_fact_id: uuid.UUID,
) -> RelationRead:
    return RelationRead(
        direction=direction,
        type=edge.type,
        other_fact_id=other_fact_id,
        created_at=edge.created_at,
    )
