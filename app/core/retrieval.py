"""Tenant-scoped retrieval helpers used by the read endpoints.

Temporal answers come from the ``[valid_from, valid_to)`` window on facts.
Current answers may be served from Redis, but point-in-time answers always use
PostgreSQL (a cache keyed only by entity cannot safely answer arbitrary dates).
No helper here calls an LLM or an embedding model.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Entity, Fact

READABLE_STATUSES = ("active", "historical", "disputed")
CURRENT_STATUSES = ("active", "disputed")


class AmbiguousEntityError(LookupError):
    """An entity name resolves to more than one entity type."""


def as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


async def resolve_entity(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    identifier: str,
    entity_type: str | None = None,
) -> Entity | None:
    """Resolve an entity by UUID or by name.

    Names are unique per ``(tenant, type, name)``. When a caller omits the type
    and two types share a name, raise ``AmbiguousEntityError`` rather than
    silently choosing one.
    """
    try:
        entity_id = uuid.UUID(identifier)
    except ValueError:
        entity_id = None

    if entity_id is not None:
        filters = [Entity.tenant_id == tenant_id, Entity.id == entity_id]
        if entity_type is not None:
            filters.append(Entity.type == entity_type)
        entity = await session.scalar(select(Entity).where(*filters))
        if entity is not None:
            return entity

    filters = [Entity.tenant_id == tenant_id, Entity.name == identifier]
    if entity_type is not None:
        filters.append(Entity.type == entity_type)
    rows = (
        await session.execute(select(Entity).where(*filters).order_by(Entity.id).limit(2))
    ).scalars().all()
    if len(rows) > 1:
        raise AmbiguousEntityError("entity name matches more than one type")
    return rows[0] if rows else None


async def current_facts(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    entity_id: uuid.UUID,
    attribute: str | None = None,
) -> list[Fact]:
    """All open current facts for an entity, regardless of valid_from.

    ``valid_from`` is filtered by callers against their reference instant so
    the same cache entry remains correct as time advances.
    """
    filters = [
        Fact.tenant_id == tenant_id,
        Fact.entity_id == entity_id,
        Fact.valid_to.is_(None),
        Fact.status.in_(CURRENT_STATUSES),
    ]
    if attribute is not None:
        filters.append(Fact.attribute == attribute)
    rows = await session.execute(
        select(Fact)
        .where(*filters)
        .order_by(Fact.attribute, Fact.valid_from, Fact.id)
    )
    return list(rows.scalars())


async def facts_as_of(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    entity_id: uuid.UUID,
    as_of: datetime,
    attribute: str | None = None,
    context: dict[str, Any] | None = None,
) -> list[Fact]:
    """Facts whose validity window contains ``as_of`` (half-open interval)."""
    filters = [
        Fact.tenant_id == tenant_id,
        Fact.entity_id == entity_id,
        Fact.valid_from <= as_of,
        or_(Fact.valid_to.is_(None), Fact.valid_to > as_of),
        Fact.status.in_(READABLE_STATUSES),
    ]
    if attribute is not None:
        filters.append(Fact.attribute == attribute)
    if context:
        filters.append(Fact.context.contains(context))
    rows = await session.execute(
        select(Fact)
        .where(*filters)
        .order_by(Fact.attribute, Fact.valid_from, Fact.id)
    )
    return list(rows.scalars())


def context_matches(fact_context: dict[str, Any], wanted: dict[str, Any] | None) -> bool:
    """A context filter is a subset match, so callers need not repeat keys."""
    if not wanted:
        return True
    return all(fact_context.get(key) == value for key, value in wanted.items())


async def entity_fact_signature(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    entity_id: uuid.UUID,
) -> tuple[int, int]:
    """Cheap revision signature for all rows belonging to one entity.

    Every resolver write increments ``version`` on the row it changes and inserts
    a new row for a new fact, so ``(count, sum(version))`` changes after any
    accepted write, replacement, merge, rejection, or human resolution. The
    read path checks this signature before trusting a Redis entry, which closes
    the window between a database commit and best-effort cache invalidation.
    """
    count, version_sum = (
        await session.execute(
            select(
                func.count(Fact.id),
                func.coalesce(func.sum(Fact.version), 0),
            ).where(Fact.tenant_id == tenant_id, Fact.entity_id == entity_id)
        )
    ).one()
    return int(count), int(version_sum)
