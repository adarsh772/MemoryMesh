"""Read-cache keys, helpers, and invalidation.

The read API caches the current fact set per entity. Writes and conflict
resolutions delete the entity entry (and the tenant's open-conflict cache) so a
later read cannot observe a fact that was replaced before the write completed.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

logger = logging.getLogger(__name__)

_ENTITY = "memorymesh:cache:entity"
_CONFLICTS = "memorymesh:cache:conflicts"


def entity_cache_key(tenant_id: uuid.UUID, entity_id: uuid.UUID) -> str:
    return f"{_ENTITY}:{tenant_id}:{entity_id}"


def conflicts_cache_key(tenant_id: uuid.UUID) -> str:
    return f"{_CONFLICTS}:{tenant_id}"


async def get_json(redis: Any, key: str) -> Any | None:
    """Best-effort cache read. A cache outage must not fail a read request."""
    try:
        raw = await redis.get(key)
    except Exception as exc:  # redis may be unavailable; reads degrade to SQL
        logger.warning("cache_get_failed", extra={"event": type(exc).__name__})
        return None
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        logger.warning("cache_payload_invalid", extra={"event": "cache_payload_invalid"})
        return None


async def set_json(redis: Any, key: str, payload: Any, ttl_seconds: int) -> None:
    """Best-effort cache write. Never fail the request because Redis is down."""
    if ttl_seconds <= 0:
        return
    try:
        await redis.set(key, json.dumps(payload, separators=(",", ":")), ex=ttl_seconds)
    except Exception as exc:
        logger.warning("cache_set_failed", extra={"event": type(exc).__name__})


async def invalidate_fact_cache(
    redis: Any, *, tenant_id: uuid.UUID, entity_id: uuid.UUID
) -> None:
    """Best-effort delete after a committed write.

    The query cache also validates a database signature, so a missed delete
    during a Redis outage cannot serve a stale current fact.
    """
    try:
        await redis.delete(
            entity_cache_key(tenant_id, entity_id),
            conflicts_cache_key(tenant_id),
        )
    except Exception as exc:
        logger.warning(
            "cache_invalidate_failed",
            extra={"event": type(exc).__name__, "tenant_id": str(tenant_id)},
        )
