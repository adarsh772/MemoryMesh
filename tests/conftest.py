"""Pytest fixtures.

By default the suite provisions an embedded PostgreSQL 16 + pgvector server
(``pgserver``, dev dependency) so tests are hermetic and need no Docker.
Set ``TEST_DATABASE_URL`` to run against an external database instead; that
database must exist and the connecting role must be able to CREATE EXTENSION
and CREATE ROLE.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings
from helpers import (
    admin_dsn,
    async_url,
    create_database,
    drop_database,
    run_alembic,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def pg_uri(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    external = os.environ.get("TEST_DATABASE_URL")
    if external:
        yield external
        return

    import pgserver

    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata"))
    try:
        server.psql("CREATE EXTENSION IF NOT EXISTS vector")
        yield server.get_uri()
    finally:
        server.cleanup()


@pytest.fixture(scope="session")
def database_url(pg_uri: str) -> Iterator[str]:
    external = os.environ.get("TEST_DATABASE_URL")
    if external:
        url = async_url(external)
        run_alembic(url, "upgrade")
        yield url
        return

    maintenance = admin_dsn(pg_uri)
    name = f"mm_test_{uuid.uuid4().hex[:10]}"
    asyncio.run(create_database(maintenance, name))
    url = async_url(admin_dsn(pg_uri, database=name))
    try:
        run_alembic(url, "upgrade")
        yield url
    finally:
        asyncio.run(drop_database(maintenance, name))


@pytest.fixture
def test_settings(database_url: str) -> Settings:
    return Settings(
        environment="test",
        database_url=database_url,
        db_app_role="memorymesh_app",
        redis_url="redis://127.0.0.1:1/0",
        readiness_timeout_seconds=0.5,
        secret_key="test-secret-key-not-for-production",
        log_level="WARNING",
        log_format="console",
        queue_shard_count=4,
        queue_shard_lease_ms=0,
        queue_claim_min_idle_ms=0,
        queue_recover_interval_seconds=0.0,
        worker_poll_seconds=0.01,
        retry_base_seconds=0.0,
        retry_max_seconds=0.0,
        retry_max_attempts=3,
        query_cache_ttl_seconds=30,
        # Keep functional tests far from the limiter; the limiter has its own test.
        rate_limit_requests=100_000,
        rate_limit_window_seconds=60,
    )


@pytest.fixture
async def fake_redis() -> AsyncIterator[object]:
    import fakeredis.aioredis

    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture
async def app(test_settings: Settings, fake_redis: object) -> AsyncIterator[object]:
    from app.main import create_app

    application = create_app(test_settings, redis_client=fake_redis)  # type: ignore[arg-type]
    try:
        yield application
    finally:
        await application.state.usage.stop()
        await application.state.engine.dispose()


@pytest.fixture
async def client(app: object) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


@pytest.fixture
async def admin_engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(database_url)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
async def _clean_database(admin_engine: AsyncEngine) -> AsyncIterator[None]:
    async with admin_engine.begin() as connection:
        await connection.execute(
            text(
                "TRUNCATE fact_provenance, conflicts, facts, relations, decisions, "
                "usage_events, entities, sources, api_keys CASCADE"
            )
        )
    yield
