"""Row-level security: tenant isolation, fail-closed context, pool safety."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)

from app.db.models import Entity, Fact
from app.db.session import apply_scope, tenant_session
from helpers import seed_tenant

APP_ROLE = "memorymesh_app"


async def _snapshot(
    session_factory: async_sessionmaker[object],
    tenant_id: uuid.UUID | None,
) -> tuple[int, list[uuid.UUID]]:
    async with session_factory() as session:  # type: ignore[operator]
        async with session.begin():  # type: ignore[union-attr]
            await apply_scope(session, role=APP_ROLE, tenant_id=tenant_id)  # type: ignore[arg-type]
            pid = await session.scalar(text("SELECT pg_backend_pid()"))  # type: ignore[union-attr]
            rows = list(
                (
                    await session.execute(select(Fact.tenant_id))  # type: ignore[union-attr]
                ).scalars()
            )
            return int(pid), rows


async def test_tenant_a_cannot_read_tenant_b(
    app: object,
    admin_engine: AsyncEngine,
) -> None:
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    await seed_tenant(admin_engine, tenant_a, value="3.10")
    await seed_tenant(admin_engine, tenant_b, value="3.12")

    session_factory = app.state.session_factory  # type: ignore[attr-defined]

    async with tenant_session(session_factory, role=APP_ROLE, tenant_id=tenant_a) as session:
        facts = (await session.execute(select(Fact))).scalars().all()

    assert len(facts) == 1
    assert facts[0].tenant_id == tenant_a
    assert facts[0].value == {"value": "3.10"}

    async with tenant_session(session_factory, role=APP_ROLE, tenant_id=tenant_b) as session:
        facts_b = (await session.execute(select(Fact))).scalars().all()

    assert len(facts_b) == 1
    assert facts_b[0].tenant_id == tenant_b


async def test_without_tenant_context_nothing_is_visible(
    app: object,
    admin_engine: AsyncEngine,
) -> None:
    tenant = uuid.uuid4()
    await seed_tenant(admin_engine, tenant)
    session_factory = app.state.session_factory  # type: ignore[attr-defined]

    async with session_factory() as session:
        async with session.begin():
            await apply_scope(session, role=APP_ROLE)
            assert await session.scalar(select(func.count()).select_from(Fact)) == 0
            assert await session.scalar(select(func.count()).select_from(Entity)) == 0

    # Without downgrading the role, the superuser/owner still sees the row.
    async with app.state.engine.connect() as connection:  # type: ignore[attr-defined]
        assert await connection.scalar(select(func.count()).select_from(Fact)) == 1


async def test_cross_tenant_insert_is_rejected_by_rls(
    app: object,
    admin_engine: AsyncEngine,
) -> None:
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    entity_b, _ = await seed_tenant(admin_engine, tenant_b)
    session_factory = app.state.session_factory  # type: ignore[attr-defined]

    with pytest.raises(DBAPIError) as raised:
        async with session_factory() as session:
            async with session.begin():
                await apply_scope(session, role=APP_ROLE, tenant_id=tenant_a)
                session.add(
                    Fact(
                        tenant_id=tenant_b,
                        entity_id=entity_b,
                        attribute="python_version",
                        value={"value": "3.99"},
                        idempotency_key="cross-tenant-write",
                    )
                )
                await session.flush()

    assert "row-level security" in str(raised.value).lower()


async def test_cross_tenant_entity_insert_is_rejected_by_rls(
    app: object,
) -> None:
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    session_factory = app.state.session_factory  # type: ignore[attr-defined]

    with pytest.raises(DBAPIError) as raised:
        async with session_factory() as session:
            async with session.begin():
                await apply_scope(session, role=APP_ROLE, tenant_id=tenant_a)
                session.add(Entity(tenant_id=tenant_b, type="server", name="intruder"))
                await session.flush()

    assert "row-level security" in str(raised.value).lower()


async def test_single_connection_pool_does_not_leak_context(
    database_url: str,
    admin_engine: AsyncEngine,
) -> None:
    """With pool_size=1 the same backend serves every checkout; tenant context
    must reset between transactions (SET LOCAL only)."""
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    await seed_tenant(admin_engine, tenant_a)
    await seed_tenant(admin_engine, tenant_b)

    engine = create_async_engine(database_url, pool_size=1, max_overflow=0)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        pid_a, rows_a = await _snapshot(session_factory, tenant_a)
        pid_b, rows_b = await _snapshot(session_factory, tenant_b)
        pid_none, rows_none = await _snapshot(session_factory, None)

        assert pid_a == pid_b == pid_none, "test must reuse one pooled connection"
        assert rows_a == [tenant_a]
        assert rows_b == [tenant_b]
        assert rows_none == [], "missing tenant must fail closed"
    finally:
        await engine.dispose()
