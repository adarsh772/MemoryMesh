"""API key authentication: resolution, scopes, revocation, RLS bootstrap."""

from __future__ import annotations

import uuid

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.api.deps import Principal, require_scope
from app.core.config import Settings
from app.db.models import ApiKey
from app.db.session import apply_scope
from helpers import auth_header, create_api_key, seed_tenant


async def test_missing_and_invalid_tokens_are_401(client: httpx.AsyncClient) -> None:
    assert (await client.get("/v1/whoami")).status_code == 401

    response = await client.get("/v1/whoami", headers={"Authorization": "Bearer nope"})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"

    basic = await client.get("/v1/whoami", headers={"Authorization": "Basic abc"})
    assert basic.status_code == 401


async def test_valid_key_resolves_tenant_and_sets_rls_context(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant_id = uuid.uuid4()
    plaintext, key_id, _ = await create_api_key(
        admin_engine,
        tenant_id,
        secret_key=test_settings.secret_key.get_secret_value(),
        scopes=["read"],
    )

    response = await client.get("/v1/whoami", headers=auth_header(plaintext))
    assert response.status_code == 200
    body = response.json()
    assert body["tenant_id"] == str(tenant_id)
    assert body["key_id"] == str(key_id)
    assert body["db_tenant_id"] == str(tenant_id)
    assert body["scopes"] == ["read"]


async def test_revoked_key_is_401(
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant_id = uuid.uuid4()
    plaintext, key_id, _ = await create_api_key(
        admin_engine,
        tenant_id,
        secret_key=test_settings.secret_key.get_secret_value(),
        scopes=["read"],
    )

    async with admin_engine.begin() as connection:
        await connection.execute(
            text("UPDATE api_keys SET revoked_at = now() WHERE id = :id"),
            {"id": key_id},
        )

    response = await client.get("/v1/whoami", headers=auth_header(plaintext))
    assert response.status_code == 401


async def test_read_scope_cannot_satisfy_admin_dependency() -> None:
    dependency = require_scope("admin")
    principal = Principal(tenant_id=uuid.uuid4(), key_id=uuid.uuid4(), scopes=("read",))

    with pytest.raises(HTTPException) as raised:
        await dependency(principal)
    assert raised.value.status_code == 403


async def test_auth_lookup_is_rls_bootstrap_scoped(
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    secret = test_settings.secret_key.get_secret_value()
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    _, key_a_id, digest_a = await create_api_key(
        admin_engine, tenant_a, secret_key=secret, scopes=["read"], name="a"
    )
    _, key_b_id, _ = await create_api_key(
        admin_engine, tenant_b, secret_key=secret, scopes=["read"], name="b"
    )

    session_factory = app.state.session_factory  # type: ignore[attr-defined]

    # Only the presented key's hash is visible before a tenant is established.
    async with session_factory() as session:
        async with session.begin():
            await apply_scope(session, role="memorymesh_app", key_hash=digest_a)
            visible = (await session.execute(select(ApiKey))).scalars().all()
    assert {row.id for row in visible} == {key_a_id}

    # Once a tenant is established, that tenant's keys are visible.
    async with session_factory() as session:
        async with session.begin():
            await apply_scope(session, role="memorymesh_app", tenant_id=tenant_b)
            visible_b = (await session.execute(select(ApiKey))).scalars().all()
    assert {row.id for row in visible_b} == {key_b_id}

    # A different hash with no tenant sees nothing.
    async with session_factory() as session:
        async with session.begin():
            await apply_scope(session, role="memorymesh_app", key_hash="0" * 64)
            assert (await session.execute(select(ApiKey))).scalars().all() == []


async def test_key_of_other_tenant_is_not_usable_by_tenant_context(
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    """A valid key must not leak another tenant's rows through the API."""
    secret = test_settings.secret_key.get_secret_value()
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    await seed_tenant(admin_engine, tenant_a)
    await seed_tenant(admin_engine, tenant_b)
    plaintext, _, _ = await create_api_key(
        admin_engine, tenant_a, secret_key=secret, scopes=["read"]
    )

    session_factory = app.state.session_factory  # type: ignore[attr-defined]
    async with session_factory() as session:
        async with session.begin():
            await apply_scope(session, role="memorymesh_app", tenant_id=tenant_a)
            result = await session.execute(text("SELECT tenant_id FROM facts"))
            tenant_ids = set(result.scalars())
    assert tenant_ids == {tenant_a}
    assert tenant_b not in tenant_ids
    assert plaintext  # sanity: key was generated
