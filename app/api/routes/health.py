"""Liveness and readiness probes."""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Request, Response, status
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings
from app.core.metrics import record_dependency

logger = logging.getLogger(__name__)
router = APIRouter(tags=["system"])


@router.get("/healthz", summary="Liveness probe")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


async def _check_database(request: Request, deadline: float) -> str:
    engine = request.app.state.engine
    try:
        async with asyncio.timeout(deadline):
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
        record_dependency("database", True)
        return "ok"
    except (TimeoutError, SQLAlchemyError, OSError) as exc:
        record_dependency("database", False)
        logger.warning(
            "readiness_database_failed",
            extra={"event": "readiness_database_failed", "error_type": type(exc).__name__},
        )
        return "error"


async def _check_redis(settings: Settings, deadline: float) -> str:
    if not settings.redis_url:
        record_dependency("redis", True)
        return "not_configured"

    client = Redis.from_url(
        settings.redis_url,
        socket_connect_timeout=deadline,
        socket_timeout=deadline,
    )
    try:
        async with asyncio.timeout(deadline):
            await client.ping()
        record_dependency("redis", True)
        return "ok"
    except (TimeoutError, OSError, RedisError) as exc:
        record_dependency("redis", False)
        logger.warning(
            "readiness_redis_failed",
            extra={"event": "readiness_redis_failed", "error_type": type(exc).__name__},
        )
        return "error"
    finally:
        await client.aclose()


@router.get("/readyz", summary="Readiness probe")
async def readyz(request: Request, response: Response) -> dict[str, object]:
    settings: Settings = request.app.state.settings
    timeout = settings.readiness_timeout_seconds

    db_status, redis_status = await asyncio.gather(
        _check_database(request, timeout),
        _check_redis(settings, timeout),
    )

    checks = {"database": db_status, "redis": redis_status}
    ready = all(value == "ok" for value in checks.values())
    response.status_code = status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ok" if ready else "unavailable", "checks": checks}
