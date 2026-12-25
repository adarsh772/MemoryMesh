"""Write path: accept facts, persist as pending, enqueue for the worker."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import Principal, require_scope
from app.api.schemas import FactAccepted, FactCreate
from app.core.config import Settings
from app.core.metrics import record_fact_submitted
from app.db.models import Fact
from app.db.session import apply_scope

logger = logging.getLogger(__name__)
router = APIRouter(tags=["facts"])


def _fingerprint(payload: FactCreate) -> str:
    canonical = json.dumps(
        payload.model_dump(mode="json", exclude={"idempotency_key"}),
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def _upsert_entity(
    session: AsyncSession, tenant_id: uuid.UUID, entity_type: str, name: str
) -> uuid.UUID:
    entity_id: uuid.UUID | None = await session.scalar(
        text(
            "INSERT INTO entities (tenant_id, type, name) "
            "VALUES (:tenant_id, :type, :name) "
            "ON CONFLICT (tenant_id, type, name) DO NOTHING "
            "RETURNING id"
        ),
        {"tenant_id": tenant_id, "type": entity_type, "name": name},
    )
    if entity_id is None:
        entity_id = await session.scalar(
            text(
                "SELECT id FROM entities "
                "WHERE tenant_id = :tenant_id AND type = :type AND name = :name"
            ),
            {"tenant_id": tenant_id, "type": entity_type, "name": name},
        )
    if entity_id is None:  # pragma: no cover - conflict without a visible row
        raise HTTPException(status_code=500, detail="entity resolution failed")
    return entity_id


async def _upsert_source(
    session: AsyncSession, tenant_id: uuid.UUID, name: str
) -> uuid.UUID:
    source_id: uuid.UUID | None = await session.scalar(
        text(
            "INSERT INTO sources (tenant_id, name, type) "
            "VALUES (:tenant_id, :name, 'api') "
            "ON CONFLICT (tenant_id, name) DO NOTHING "
            "RETURNING id"
        ),
        {"tenant_id": tenant_id, "name": name},
    )
    if source_id is None:
        source_id = await session.scalar(
            text("SELECT id FROM sources WHERE tenant_id = :tenant_id AND name = :name"),
            {"tenant_id": tenant_id, "name": name},
        )
    if source_id is None:  # pragma: no cover
        raise HTTPException(status_code=500, detail="source resolution failed")
    return source_id


def _idempotency_key(header_value: str | None, payload: FactCreate) -> str:
    key = (header_value or payload.idempotency_key or "").strip()
    if not key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Idempotency-Key header is required",
        )
    if len(key) > 200:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Idempotency-Key is too long",
        )
    return key


@router.post(
    "/v1/facts",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=FactAccepted,
    summary="Submit a fact for asynchronous processing",
)
async def add_fact(
    payload: FactCreate,
    request: Request,
    principal: Principal = Depends(require_scope("write")),
    idempotency_header: str | None = Header(default=None, alias="Idempotency-Key"),
) -> FactAccepted:
    key = _idempotency_key(idempotency_header, payload)
    settings: Settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    queue = request.app.state.queue

    tenant_id = principal.tenant_id
    observed_at = payload.observed_at or datetime.now(UTC)
    fingerprint = _fingerprint(payload)
    asserted_by = payload.asserted_by or f"api_key:{principal.key_id}"

    fact_status = "pending"
    replay = False
    entity_id: uuid.UUID | None = None
    fact_id: uuid.UUID | None = None

    async with session_factory() as session:
        async with session.begin():
            await apply_scope(session, role=settings.db_app_role, tenant_id=tenant_id)

            entity_id = await _upsert_entity(
                session, tenant_id, payload.entity_type, payload.entity
            )
            source_id = (
                await _upsert_source(session, tenant_id, payload.source)
                if payload.source
                else None
            )

            inserted: uuid.UUID | None = await session.scalar(
                text(
                    "INSERT INTO facts ("
                    "tenant_id, entity_id, attribute, value, context, valid_from, "
                    "status, source_id, asserted_by, idempotency_key, raw_text, request_hash"
                    ") VALUES ("
                    ":tenant_id, :entity_id, :attribute, CAST(:value AS jsonb), "
                    "CAST(:context AS jsonb), :valid_from, 'pending', :source_id, "
                    ":asserted_by, :idempotency_key, :raw_text, :request_hash"
                    ") ON CONFLICT (tenant_id, idempotency_key) DO NOTHING "
                    "RETURNING id"
                ),
                {
                    "tenant_id": tenant_id,
                    "entity_id": entity_id,
                    "attribute": payload.attribute,
                    "value": json.dumps(payload.value, separators=(",", ":")),
                    "context": json.dumps(payload.context, separators=(",", ":")),
                    "valid_from": observed_at,
                    "source_id": source_id,
                    "asserted_by": asserted_by,
                    "idempotency_key": key,
                    "raw_text": payload.raw_text,
                    "request_hash": fingerprint,
                },
            )

            if inserted is None:
                existing = (
                    await session.execute(
                        select(Fact).where(
                            Fact.tenant_id == tenant_id,
                            Fact.idempotency_key == key,
                        )
                    )
                ).scalar_one_or_none()
                if existing is None:  # pragma: no cover - conflict without a visible row
                    raise HTTPException(
                        status_code=500, detail="idempotency resolution failed"
                    )
                if existing.request_hash != fingerprint:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Idempotency-Key was already used with a different payload",
                    )
                fact_id = existing.id
                entity_id = existing.entity_id
                fact_status = existing.status
                replay = True
            else:
                fact_id = inserted

    if fact_id is None or entity_id is None:  # pragma: no cover - defensive
        raise HTTPException(status_code=500, detail="fact persistence failed")

    if fact_status == "pending":
        try:
            await queue.publish(
                tenant_id=tenant_id,
                entity_id=entity_id,
                fact_id=fact_id,
            )
        except Exception:
            logger.exception(
                "queue_publish_failed",
                extra={"event": "queue_publish_failed", "fact_id": str(fact_id)},
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="write queue unavailable",
            ) from None

    record_fact_submitted(replayed=replay)
    return FactAccepted(
        fact_id=fact_id,
        status=fact_status,
        idempotent_replay=replay,
    )
