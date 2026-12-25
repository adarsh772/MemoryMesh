"""Candidate finder: exact SQL first, pgvector only for attribute fuzz.

Exact attribute matches are authoritative. Vector search runs only when there
is no exact candidate, so a semantically similar attribute can be surfaced for
human review rather than silently treated as the same key.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Fact, Source


@dataclass(frozen=True, slots=True)
class Candidate:
    fact_id: uuid.UUID
    attribute: str
    value: Any
    context: dict[str, Any]
    observed_at: datetime
    reliability: float
    source_id: uuid.UUID | None
    status: str = "active"
    similarity: float | None = None


def _reliability(value: Decimal | None, default: float) -> float:
    return default if value is None else float(value)


async def find_candidates(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    entity_id: uuid.UUID,
    attribute: str,
    exclude_fact_id: uuid.UUID,
    incoming_embedding: list[float] | None,
    similarity_threshold: float,
    fuzzy_limit: int = 3,
    default_reliability: float = 0.5,
) -> tuple[list[Candidate], list[Candidate]]:
    exact_rows = (
        await session.execute(
            select(Fact, Source.reliability)
            .outerjoin(
                Source,
                and_(
                    Source.id == Fact.source_id,
                    Source.tenant_id == Fact.tenant_id,
                ),
            )
            .where(
                Fact.tenant_id == tenant_id,
                Fact.entity_id == entity_id,
                Fact.attribute == attribute,
                Fact.id != exclude_fact_id,
                Fact.valid_to.is_(None),
                Fact.status.in_(("active", "disputed")),
            )
            .order_by(Fact.valid_from.desc())
        )
    ).all()

    exact = [
        Candidate(
            fact_id=fact.id,
            attribute=fact.attribute,
            value=fact.value,
            context=fact.context,
            observed_at=fact.valid_from,
            reliability=_reliability(reliability, default_reliability),
            source_id=fact.source_id,
            status=fact.status,
        )
        for fact, reliability in exact_rows
    ]
    if exact or incoming_embedding is None:
        return exact, []

    norm = math.sqrt(sum(component * component for component in incoming_embedding))
    if norm == 0:
        return [], []

    distance = Fact.attribute_embedding.cosine_distance(incoming_embedding)
    fuzzy_rows = (
        await session.execute(
            select(Fact, Source.reliability, distance.label("distance"))
            .outerjoin(
                Source,
                and_(
                    Source.id == Fact.source_id,
                    Source.tenant_id == Fact.tenant_id,
                ),
            )
            .where(
                Fact.tenant_id == tenant_id,
                Fact.entity_id == entity_id,
                Fact.attribute != attribute,
                Fact.id != exclude_fact_id,
                Fact.valid_to.is_(None),
                Fact.attribute_embedding.is_not(None),
                Fact.status.in_(("active", "disputed")),
            )
            .order_by(distance)
            .limit(fuzzy_limit)
        )
    ).all()

    fuzzy: list[Candidate] = []
    for fact, reliability, raw_distance in fuzzy_rows:
        similarity = 1.0 - float(raw_distance)
        if math.isnan(similarity) or similarity < similarity_threshold:
            continue
        fuzzy.append(
            Candidate(
                fact_id=fact.id,
                attribute=fact.attribute,
                value=fact.value,
                context=fact.context,
                observed_at=fact.valid_from,
                reliability=_reliability(reliability, default_reliability),
                source_id=fact.source_id,
                status=fact.status,
                similarity=similarity,
            )
        )
    return [], fuzzy
