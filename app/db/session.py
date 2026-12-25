"""Async database engine and tenant-scoped session helpers."""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def create_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_recycle=settings.db_pool_recycle_seconds,
        pool_pre_ping=True,
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


async def apply_scope(
    session: AsyncSession,
    *,
    role: str | None,
    tenant_id: uuid.UUID | None = None,
    key_hash: str | None = None,
) -> None:
    """Apply transaction-local role and RLS context.

    Must run inside an open transaction. ``SET LOCAL`` and ``set_config(...,
    true)`` are both transaction-scoped, so pooled connections never leak a
    previous tenant into the next borrower.
    """
    if role:
        if not _IDENTIFIER.match(role):
            raise ValueError("invalid database role name")
        # Identifier is validated above; it cannot be bound as a parameter.
        await session.execute(text(f'SET LOCAL ROLE "{role}"'))

    if tenant_id is not None:
        await session.execute(
            text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
            {"tenant_id": str(tenant_id)},
        )

    if key_hash is not None:
        await session.execute(
            text("SELECT set_config('app.key_hash', :key_hash, true)"),
            {"key_hash": key_hash},
        )


@asynccontextmanager
async def tenant_session(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    role: str | None,
    tenant_id: uuid.UUID,
) -> AsyncIterator[AsyncSession]:
    """Open a committed transaction scoped to one tenant.

    Used by services and tests; HTTP request scoping lives in ``app.api.deps``.
    """
    async with session_factory() as session:
        async with session.begin():
            await apply_scope(session, role=role, tenant_id=tenant_id)
            yield session
