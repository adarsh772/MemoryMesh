"""Review queue: list unresolved contradictions and apply human overrides."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import Principal, require_scope
from app.api.schemas import (
    ConflictList,
    ConflictRead,
    ConflictResolved,
    ConflictResolveRequest,
    FactSummary,
)
from app.core.cache import invalidate_fact_cache
from app.core.config import Settings
from app.core.resolver import ResolutionError, resolve_conflict
from app.db.models import Conflict, Entity, Fact
from app.db.session import apply_scope

logger = logging.getLogger(__name__)
router = APIRouter(tags=["conflicts"])


def _fact_summary(fact: Fact) -> FactSummary:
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


async def _facts_by_id(
    session: AsyncSession, tenant_id: uuid.UUID, ids: set[uuid.UUID]
) -> dict[uuid.UUID, Fact]:
    if not ids:
        return {}
    rows = await session.execute(
        select(Fact).where(Fact.tenant_id == tenant_id, Fact.id.in_(ids))
    )
    return {fact.id: fact for fact in rows.scalars()}


async def _entity_names(
    session: AsyncSession, tenant_id: uuid.UUID, ids: set[uuid.UUID]
) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = await session.execute(
        select(Entity.id, Entity.name).where(
            Entity.tenant_id == tenant_id, Entity.id.in_(ids)
        )
    )
    return {entity_id: name for entity_id, name in rows}


def _read(
    conflict: Conflict,
    *,
    facts: dict[uuid.UUID, Fact],
    names: dict[uuid.UUID, str],
) -> ConflictRead | None:
    incoming = facts.get(conflict.incoming_fact_id)
    if incoming is None:  # RLS or a missing row: never leak a partial item
        return None
    existing = facts.get(conflict.existing_fact_id) if conflict.existing_fact_id else None
    return ConflictRead(
        id=conflict.id,
        entity_id=conflict.entity_id,
        entity=names.get(conflict.entity_id),
        attribute=conflict.attribute,
        status=conflict.status,
        reason=conflict.reason,
        method=conflict.method,
        model=conflict.model,
        resolution=conflict.resolution,
        created_at=conflict.created_at,
        resolved_at=conflict.resolved_at,
        incoming=_fact_summary(incoming),
        existing=_fact_summary(existing) if existing is not None else None,
    )


@router.get(
    "/v1/conflicts",
    response_model=ConflictList,
    summary="List contradictions awaiting or receiving review",
)
async def list_conflicts(
    request: Request,
    conflict_status: Literal["open", "resolved", "all"] = Query(
        default="open", alias="status"
    ),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    principal: Principal = Depends(require_scope("read")),
) -> ConflictList:
    settings: Settings = request.app.state.settings
    session_factory = request.app.state.session_factory

    filters = [Conflict.tenant_id == principal.tenant_id]
    if conflict_status != "all":
        filters.append(Conflict.status == conflict_status)

    async with session_factory() as session:
        async with session.begin():
            await apply_scope(
                session,
                role=settings.db_app_role,
                tenant_id=principal.tenant_id,
            )
            total = int(
                await session.scalar(
                    select(func.count()).select_from(Conflict).where(*filters)
                )
                or 0
            )
            rows = (
                await session.execute(
                    select(Conflict)
                    .where(*filters)
                    .order_by(Conflict.created_at.asc(), Conflict.id.asc())
                    .limit(limit)
                    .offset(offset)
                )
            ).scalars().all()

            fact_ids = {
                fact_id
                for conflict in rows
                for fact_id in (
                    conflict.incoming_fact_id,
                    conflict.existing_fact_id,
                )
                if fact_id is not None
            }
            facts = await _facts_by_id(session, principal.tenant_id, fact_ids)
            names = await _entity_names(
                session, principal.tenant_id, {item.entity_id for item in rows}
            )
            items = [
                read
                for read in (
                    _read(conflict, facts=facts, names=names) for conflict in rows
                )
                if read is not None
            ]

    return ConflictList(items=items, total=total, limit=limit, offset=offset)


@router.post(
    "/v1/conflicts/{conflict_id}/resolve",
    response_model=ConflictResolved,
    summary="Override a contradiction with an audited human decision",
)
async def resolve(
    conflict_id: uuid.UUID,
    payload: ConflictResolveRequest,
    request: Request,
    principal: Principal = Depends(require_scope("write")),
) -> ConflictResolved:
    settings: Settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    now = datetime.now(UTC)
    entity_id: uuid.UUID | None = None

    async with session_factory() as session:
        async with session.begin():
            await apply_scope(
                session,
                role=settings.db_app_role,
                tenant_id=principal.tenant_id,
            )
            conflict = await session.scalar(
                select(Conflict)
                .where(
                    Conflict.tenant_id == principal.tenant_id,
                    Conflict.id == conflict_id,
                )
                .with_for_update()
            )
            if conflict is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="conflict not found",
                )
            if conflict.status != "open":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="conflict is already resolved",
                )
            entity_id = conflict.entity_id
            try:
                await resolve_conflict(
                    session,
                    conflict=conflict,
                    action=payload.action,
                    reason=payload.reason,
                    resolved_by=principal.key_id,
                    settings=settings,
                    now=now,
                )
            except ResolutionError as exc:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT, detail=str(exc)
                ) from None

    if entity_id is not None:
        try:
            await invalidate_fact_cache(
                request.app.state.queue.redis,
                tenant_id=principal.tenant_id,
                entity_id=entity_id,
            )
        except Exception as exc:
            logger.warning(
                "cache_invalidation_failed",
                extra={
                    "event": "cache_invalidation_failed",
                    "tenant_id": str(principal.tenant_id),
                    "conflict_id": str(conflict_id),
                    "error_type": type(exc).__name__,
                },
            )

    return ConflictResolved(
        conflict_id=conflict_id,
        status="resolved",
        resolution=payload.action,
        resolved_at=now,
    )
