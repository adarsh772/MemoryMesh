"""Shared DB provisioning and seeding helpers for tests."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

import asyncpg
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.security import generate_api_key, hash_api_key
from app.db.models import ApiKey, Entity, Fact

ROOT = Path(__file__).resolve().parents[1]


def async_url(url: str) -> str:
    parsed = make_url(url)
    if parsed.drivername in {"postgres", "postgresql"}:
        parsed = parsed.set(drivername="postgresql+asyncpg")
    return parsed.render_as_string(hide_password=False)


def admin_dsn(url: str, database: str | None = None) -> str:
    parsed = make_url(url).set(drivername="postgresql")
    if database is not None:
        parsed = parsed.set(database=database)
    return parsed.render_as_string(hide_password=False)


def run_alembic(url: str, action: str = "upgrade") -> None:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    config.set_main_option("sqlalchemy.url", url)
    if action == "upgrade":
        command.upgrade(config, "head")
    elif action == "downgrade":
        command.downgrade(config, "base")
    else:  # pragma: no cover - guard
        raise ValueError(action)


async def create_database(dsn: str, name: str) -> None:
    connection = await asyncpg.connect(dsn)
    try:
        await connection.execute(f'CREATE DATABASE "{name}"')
    finally:
        await connection.close()


async def drop_database(dsn: str, name: str) -> None:
    connection = await asyncpg.connect(dsn)
    try:
        await connection.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = $1 AND pid <> pg_backend_pid()",
            name,
        )
        await connection.execute(f'DROP DATABASE IF EXISTS "{name}"')
    finally:
        await connection.close()


def provision_scratch_database(pg_uri: str) -> tuple[str, str, str]:
    """Create an empty database; return ``(url, maintenance_dsn, name)``."""
    maintenance = admin_dsn(pg_uri)
    name = f"mm_scratch_{uuid.uuid4().hex[:10]}"
    asyncio.run(create_database(maintenance, name))
    return async_url(admin_dsn(pg_uri, database=name)), maintenance, name


async def seed_tenant(
    engine: AsyncEngine,
    tenant_id: uuid.UUID,
    *,
    value: Any = "3.12",
) -> tuple[uuid.UUID, uuid.UUID]:
    """Insert one entity and one current fact as the admin (RLS-bypassing) role."""
    async with AsyncSession(engine, expire_on_commit=False) as session:
        async with session.begin():
            entity = Entity(
                tenant_id=tenant_id,
                type="server",
                name=f"srv-{tenant_id.hex[:8]}",
            )
            session.add(entity)
            await session.flush()

            fact = Fact(
                tenant_id=tenant_id,
                entity_id=entity.id,
                attribute="python_version",
                value={"value": value},
                idempotency_key=f"seed-{tenant_id.hex}",
                status="active",
            )
            session.add(fact)
            await session.flush()
            return entity.id, fact.id


async def create_api_key(
    engine: AsyncEngine,
    tenant_id: uuid.UUID,
    *,
    secret_key: str,
    scopes: list[str],
    name: str = "test-key",
) -> tuple[str, uuid.UUID, str]:
    """Return ``(plaintext, key_id, digest)``."""
    plaintext, prefix = generate_api_key()
    digest = hash_api_key(secret_key, plaintext)
    async with AsyncSession(engine, expire_on_commit=False) as session:
        async with session.begin():
            key = ApiKey(
                tenant_id=tenant_id,
                name=name,
                key_prefix=prefix,
                key_hash=digest,
                scopes=scopes,
            )
            session.add(key)
            await session.flush()
            return plaintext, key.id, digest


def auth_header(plaintext: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {plaintext}"}
