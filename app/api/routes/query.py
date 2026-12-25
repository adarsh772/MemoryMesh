"""Temporal retrieval: the only read path for facts.

No LLM, classifier, extractor, or embedding model is constructed or called here.
Current answers may be served from a per-entity Redis cache; writes and
resolutions invalidate that entry. Point-in-time answers always hit PostgreSQL
and use the half-open ``[valid_from, valid_to)`` window.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import Principal, get_session, require_scope
from app.api.schemas import FactSummary, QueryResult
from app.api.serializers import entity_read, fact_summary
from app.core.cache import entity_cache_key, get_json, set_json
from app.core.config import Settings
from app.core.retrieval import (
    AmbiguousEntityError,
    as_utc,
    context_matches,
    current_facts,
    entity_fact_signature,
    facts_as_of,
    resolve_entity,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["query"])


def _parse_context(raw: str | None) -> dict[str, Any] | None:
    if raw is None or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="context must be a JSON object",
        ) from None
    if not isinstance(parsed, dict):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="context must be a JSON object",
        )
    return parsed


def _cached_summaries(payload: Any) -> list[FactSummary] | None:
    if not isinstance(payload, dict):
        return None
    signature = payload.get("signature")
    items = payload.get("facts")
    if not isinstance(signature, list) or not isinstance(items, list):
        return None
    try:
        return [FactSummary.model_validate(item) for item in items]
    except ValidationError:
        return None


@router.get(
    "/v1/query",
    response_model=QueryResult,
    summary="Current or point-in-time facts for an entity",
)
async def query_facts(
    request: Request,
    entity: str = Query(min_length=1, max_length=512),
    attribute: str | None = Query(default=None, min_length=1, max_length=256),
    as_of: datetime | None = Query(default=None),
    context: str | None = Query(default=None),
    entity_type: str | None = Query(default=None, min_length=1, max_length=128),
    principal: Principal = Depends(require_scope("read")),
    session: AsyncSession = Depends(get_session),
) -> QueryResult:
    settings: Settings = request.app.state.settings
    wanted_context = _parse_context(context)
    reference = as_utc(as_of) or datetime.now(UTC)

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

    cached = False
    if as_of is None:
        # One entry holds every open current fact for the entity. Attribute and
        # context filters are applied in memory so one write warms many reads.
        # The signature makes a cache hit impossible if a commit landed after
        # the best-effort invalidation, so a post-replace read cannot be stale.
        cache_key = entity_cache_key(principal.tenant_id, found.id)
        summaries: list[FactSummary] | None = None
        if settings.query_cache_ttl_seconds > 0:
            signature = await entity_fact_signature(
                session,
                tenant_id=principal.tenant_id,
                entity_id=found.id,
            )
            payload = await get_json(request.app.state.redis, cache_key)
            cached_signature = (
                payload.get("signature") if isinstance(payload, dict) else None
            )
            if (
                isinstance(cached_signature, list)
                and tuple(cached_signature) == signature
            ):
                summaries = _cached_summaries(payload)
                cached = summaries is not None
        if summaries is None:
            facts = await current_facts(
                session,
                tenant_id=principal.tenant_id,
                entity_id=found.id,
            )
            summaries = [fact_summary(fact) for fact in facts]
            if settings.query_cache_ttl_seconds > 0:
                await set_json(
                    request.app.state.redis,
                    cache_key,
                    {
                        "signature": list(signature),
                        "facts": [item.model_dump(mode="json") for item in summaries],
                    },
                    settings.query_cache_ttl_seconds,
                )
        summaries = [
            item
            for item in summaries
            if item.observed_at <= reference
            and (attribute is None or item.attribute == attribute)
            and context_matches(item.context, wanted_context)
        ]
    else:
        facts = await facts_as_of(
            session,
            tenant_id=principal.tenant_id,
            entity_id=found.id,
            as_of=reference,
            attribute=attribute,
            context=wanted_context,
        )
        summaries = [fact_summary(fact) for fact in facts]

    return QueryResult(
        entity=entity_read(found),
        attribute=attribute,
        as_of=reference,
        context=wanted_context,
        facts=summaries,
        cached=cached,
    )
