"""FastAPI dependencies: API key auth and tenant-scoped sessions.

Authentication lookup happens before a tenant is known. The ``api_keys`` RLS
policy allows a row when its ``key_hash`` matches the transaction-local
``app.key_hash`` GUC, so no role bypass and no ``SECURITY DEFINER`` is needed.
"""

from __future__ import annotations

import logging
import math
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.security import has_scope, hash_api_key
from app.db.models import ApiKey
from app.db.session import apply_scope

logger = logging.getLogger(__name__)

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True, slots=True)
class Principal:
    tenant_id: uuid.UUID
    key_id: uuid.UUID
    scopes: tuple[str, ...]


def _unauthorized(detail: str = "invalid or missing API key") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


async def authenticate(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> Principal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()

    settings: Settings = request.app.state.settings
    digest = hash_api_key(settings.secret_key.get_secret_value(), credentials.credentials)
    session_factory = request.app.state.session_factory

    try:
        async with session_factory() as session:
            async with session.begin():
                await apply_scope(session, role=settings.db_app_role, key_hash=digest)
                result = await session.execute(
                    select(ApiKey).where(
                        ApiKey.key_hash == digest,
                        ApiKey.revoked_at.is_(None),
                    )
                )
                api_key = result.scalar_one_or_none()
    except SQLAlchemyError:
        logger.exception("api_key_lookup_failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="authentication backend unavailable",
        ) from None

    if api_key is None:
        raise _unauthorized()

    principal = Principal(
        tenant_id=api_key.tenant_id,
        key_id=api_key.id,
        scopes=tuple(api_key.scopes),
    )
    request.state.principal = principal
    request.state.tenant_id = principal.tenant_id
    await _enforce_rate_limit(request, settings, principal)
    await _record_usage(request, principal)
    return principal


async def _enforce_rate_limit(
    request: Request, settings: Settings, principal: Principal
) -> None:
    """Fixed-window per-API-key limit.

    Redis failures fail open: authentication and database-backed reads must
    remain available when the limiter's dependency is degraded.
    """
    limit = settings.rate_limit_requests
    window = max(1, settings.rate_limit_window_seconds)
    if limit <= 0:
        return

    now = time.time()
    bucket = int(now // window)
    retry_after = max(1, math.ceil(window - (now % window)))
    key = f"{settings.rate_limit_prefix}:{principal.key_id}:{bucket}"
    try:
        count = int(await request.app.state.redis.incr(key))
        await request.app.state.redis.expire(key, window + 1)
    except Exception as exc:
        logger.warning(
            "rate_limit_unavailable",
            extra={"event": type(exc).__name__, "key_id": str(principal.key_id)},
        )
        return

    if count > limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )


async def _record_usage(request: Request, principal: Principal) -> None:
    """Queue usage accounting; never wait for an insert on the request path."""
    usage = getattr(request.app.state, "usage", None)
    if usage is None:
        return
    usage.record(
        tenant_id=principal.tenant_id,
        api_key_id=principal.key_id,
        endpoint=request.url.path,
    )


def require_scope(required: str) -> Callable[..., Awaitable[Principal]]:
    async def dependency(principal: Principal = Depends(authenticate)) -> Principal:
        if not has_scope(principal.scopes, required):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"missing required scope: {required}",
            )
        return principal

    return dependency


async def get_session(
    request: Request,
    principal: Principal = Depends(authenticate),
) -> AsyncIterator[AsyncSession]:
    """Yield a session whose transaction is pinned to the caller's tenant."""
    settings: Settings = request.app.state.settings
    session_factory = request.app.state.session_factory

    async with session_factory() as session:
        async with session.begin():
            await apply_scope(
                session,
                role=settings.db_app_role,
                tenant_id=principal.tenant_id,
            )
            yield session
