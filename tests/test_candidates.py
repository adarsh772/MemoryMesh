"""Candidate finder: exact rows first, pgvector only when exact is empty."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.candidates import find_candidates
from app.core.embedding import HashingEmbedder
from app.db.models import Entity, Fact, Source
from app.db.session import tenant_session

NOW = datetime(2026, 1, 1, tzinfo=UTC)


async def _seed_fact(
    engine: AsyncEngine,
    *,
    tenant_id: uuid.UUID,
    entity_id: uuid.UUID,
    attribute: str,
    value: object,
    observed_at: datetime,
    status: str = "active",
    valid_to: datetime | None = None,
    attribute_embedding: list[float] | None = None,
    reliability: float = 0.9,
) -> uuid.UUID:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        async with session.begin():
            source = Source(
                tenant_id=tenant_id,
                name=f"src-{uuid.uuid4().hex[:8]}",
                type="api",
                reliability=reliability,
            )
            session.add(source)
            await session.flush()
            fact = Fact(
                tenant_id=tenant_id,
                entity_id=entity_id,
                attribute=attribute,
                value=value,
                valid_from=observed_at,
                valid_to=valid_to,
                status=status,
                source_id=source.id,
                idempotency_key=f"seed-{uuid.uuid4().hex}",
                attribute_embedding=attribute_embedding,
            )
            session.add(fact)
            await session.flush()
            return fact.id


async def _entity(engine: AsyncEngine, tenant_id: uuid.UUID, name: str) -> uuid.UUID:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        async with session.begin():
            entity = Entity(tenant_id=tenant_id, type="server", name=name)
            session.add(entity)
            await session.flush()
            return entity.id


async def _find(
    engine: AsyncEngine,
    *,
    tenant_id: uuid.UUID,
    entity_id: uuid.UUID,
    attribute: str,
    exclude_fact_id: uuid.UUID,
    embedding: list[float] | None,
    threshold: float = 0.82,
):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with tenant_session(
        factory, role="memorymesh_app", tenant_id=tenant_id
    ) as session:
        return await find_candidates(
            session,
            tenant_id=tenant_id,
            entity_id=entity_id,
            attribute=attribute,
            exclude_fact_id=exclude_fact_id,
            incoming_embedding=embedding,
            similarity_threshold=threshold,
        )


async def test_exact_match_excludes_history_pending_and_other_tenants(
    admin_engine: AsyncEngine,
) -> None:
    tenant = uuid.uuid4()
    other = uuid.uuid4()
    entity = await _entity(admin_engine, tenant, "srv-a")
    other_entity = await _entity(admin_engine, other, "srv-b")

    current = await _seed_fact(
        admin_engine,
        tenant_id=tenant,
        entity_id=entity,
        attribute="python_version",
        value="3.12",
        observed_at=NOW,
    )
    await _seed_fact(
        admin_engine,
        tenant_id=tenant,
        entity_id=entity,
        attribute="python_version",
        value="3.11",
        observed_at=NOW - timedelta(days=1),
        status="historical",
        valid_to=NOW,
    )
    await _seed_fact(
        admin_engine,
        tenant_id=tenant,
        entity_id=entity,
        attribute="python_version",
        value="3.13",
        observed_at=NOW + timedelta(days=1),
        status="pending",
    )
    await _seed_fact(
        admin_engine,
        tenant_id=other,
        entity_id=other_entity,
        attribute="python_version",
        value="3.9",
        observed_at=NOW,
    )
    disputed = await _seed_fact(
        admin_engine,
        tenant_id=tenant,
        entity_id=entity,
        attribute="python_version",
        value="3.10",
        observed_at=NOW - timedelta(hours=1),
        status="disputed",
    )

    exact, fuzzy = await _find(
        admin_engine,
        tenant_id=tenant,
        entity_id=entity,
        attribute="python_version",
        exclude_fact_id=uuid.uuid4(),
        embedding=None,
    )

    assert fuzzy == []
    assert {item.fact_id for item in exact} == {current, disputed}
    assert exact[0].reliability == 0.9


async def test_fuzzy_attribute_is_returned_only_without_exact_matches(
    admin_engine: AsyncEngine,
) -> None:
    tenant = uuid.uuid4()
    entity = await _entity(admin_engine, tenant, "srv-fuzzy")
    embedder = HashingEmbedder()
    existing_embedding = await embedder.embed("python version")
    incoming_embedding = await embedder.embed("python_version")

    existing = await _seed_fact(
        admin_engine,
        tenant_id=tenant,
        entity_id=entity,
        attribute="python version",
        value="3.10",
        observed_at=NOW,
        attribute_embedding=existing_embedding,
    )

    exact, fuzzy = await _find(
        admin_engine,
        tenant_id=tenant,
        entity_id=entity,
        attribute="python_version",
        exclude_fact_id=uuid.uuid4(),
        embedding=incoming_embedding,
        threshold=0.82,
    )
    assert exact == []
    assert len(fuzzy) == 1
    assert fuzzy[0].fact_id == existing
    assert fuzzy[0].similarity is not None
    assert fuzzy[0].similarity >= 0.99


async def test_exact_match_suppresses_fuzzy_results(admin_engine: AsyncEngine) -> None:
    tenant = uuid.uuid4()
    entity = await _entity(admin_engine, tenant, "srv-exact")
    embedder = HashingEmbedder()
    await _seed_fact(
        admin_engine,
        tenant_id=tenant,
        entity_id=entity,
        attribute="python version",
        value="3.10",
        observed_at=NOW,
        attribute_embedding=await embedder.embed("python version"),
    )
    exact_id = await _seed_fact(
        admin_engine,
        tenant_id=tenant,
        entity_id=entity,
        attribute="python_version",
        value="3.11",
        observed_at=NOW,
        attribute_embedding=await embedder.embed("python_version"),
    )

    exact, fuzzy = await _find(
        admin_engine,
        tenant_id=tenant,
        entity_id=entity,
        attribute="python_version",
        exclude_fact_id=uuid.uuid4(),
        embedding=await embedder.embed("python_version"),
    )
    assert {item.fact_id for item in exact} == {exact_id}
    assert fuzzy == []
