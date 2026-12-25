"""Write path API: validation, idempotency, persistence, usage accounting."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from helpers import auth_header, create_api_key


async def _write_key(
    admin_engine: AsyncEngine, settings: Settings, tenant_id: uuid.UUID
) -> str:
    plaintext, _, _ = await create_api_key(
        admin_engine,
        tenant_id,
        secret_key=settings.secret_key.get_secret_value(),
        scopes=["write"],
    )
    return plaintext


def _body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "entity": "srv-1",
        "entity_type": "server",
        "attribute": "python_version",
        "value": "3.12",
        "context": {"env": "prod"},
        "source": "deploy",
        "raw_text": "The server srv-1 runs Python 3.12",
    }
    body.update(overrides)
    return body


async def _submit(
    client: httpx.AsyncClient,
    plaintext: str,
    key: str,
    **overrides: Any,
) -> httpx.Response:
    return await client.post(
        "/v1/facts",
        json=_body(**overrides),
        headers={**auth_header(plaintext), "Idempotency-Key": key},
    )


async def test_submit_persists_pending_fact_and_enqueues(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext = await _write_key(admin_engine, test_settings, tenant)

    response = await _submit(client, plaintext, "k-1")
    assert response.status_code == 202, response.text
    submitted = response.json()
    assert submitted["status"] == "pending"
    assert submitted["idempotent_replay"] is False

    fact_id = uuid.UUID(submitted["fact_id"])
    await app.state.usage.flush()  # type: ignore[attr-defined]
    async with admin_engine.connect() as connection:
        fact = (
            await connection.execute(
                text(
                    "SELECT status, raw_text, request_hash, idempotency_key, "
                    "entity_id, tenant_id FROM facts WHERE id = :id"
                ),
                {"id": fact_id},
            )
        ).one()
        usage = (
            await connection.execute(
                text("SELECT endpoint, api_key_id FROM usage_events")
            )
        ).all()

    assert fact.status == "pending"
    assert fact.raw_text == "The server srv-1 runs Python 3.12"
    assert fact.request_hash is not None
    assert fact.idempotency_key == "k-1"
    assert fact.tenant_id == tenant
    assert [row.endpoint for row in usage] == ["/v1/facts"]
    assert usage[0].api_key_id is not None

    queue = app.state.queue  # type: ignore[attr-defined]
    shard = queue.shard_for(fact.entity_id)
    assert await queue.redis.xlen(queue.stream(shard)) == 1


async def test_usage_event_records_the_calling_key(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext, key_id, _ = await create_api_key(
        admin_engine,
        tenant,
        secret_key=test_settings.secret_key.get_secret_value(),
        scopes=["write"],
    )

    await _submit(client, plaintext, "k-usage")
    await app.state.usage.flush()  # type: ignore[attr-defined]

    async with admin_engine.connect() as connection:
        rows = (
            await connection.execute(
                text("SELECT endpoint, api_key_id FROM usage_events")
            )
        ).all()
    assert [(row.endpoint, row.api_key_id) for row in rows] == [("/v1/facts", key_id)]


async def test_missing_idempotency_key_is_rejected(
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext = await _write_key(admin_engine, test_settings, tenant)

    response = await client.post(
        "/v1/facts", json=_body(), headers=auth_header(plaintext)
    )
    assert response.status_code == 400

    async with admin_engine.connect() as connection:
        count = await connection.scalar(text("SELECT count(*) FROM facts"))
    assert count == 0


async def test_body_idempotency_key_is_accepted(
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext = await _write_key(admin_engine, test_settings, tenant)

    response = await client.post(
        "/v1/facts",
        json=_body(idempotency_key="body-key"),
        headers=auth_header(plaintext),
    )
    assert response.status_code == 202, response.text

    async with admin_engine.connect() as connection:
        stored = await connection.scalar(text("SELECT idempotency_key FROM facts"))
    assert stored == "body-key"


async def test_same_key_same_payload_creates_one_fact(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext = await _write_key(admin_engine, test_settings, tenant)

    first = await _submit(client, plaintext, "k-replay")
    second = await _submit(client, plaintext, "k-replay")
    assert first.status_code == 202
    assert second.status_code == 202
    assert first.json()["fact_id"] == second.json()["fact_id"]
    assert second.json()["idempotent_replay"] is True

    async with admin_engine.connect() as connection:
        count = await connection.scalar(text("SELECT count(*) FROM facts"))
        entity_id = await connection.scalar(text("SELECT entity_id FROM facts"))
    assert count == 1

    # A pending replay re-enqueues so a lost publish cannot strand the fact.
    queue = app.state.queue  # type: ignore[attr-defined]
    shard = queue.shard_for(entity_id)
    assert await queue.redis.xlen(queue.stream(shard)) == 2


async def test_same_key_different_payload_is_a_conflict(
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext = await _write_key(admin_engine, test_settings, tenant)

    first = await _submit(client, plaintext, "k-conflict")
    second = await _submit(client, plaintext, "k-conflict", value="3.13")
    assert first.status_code == 202
    assert second.status_code == 409

    async with admin_engine.connect() as connection:
        count = await connection.scalar(text("SELECT count(*) FROM facts"))
    assert count == 1


async def test_read_scope_cannot_write(
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext, _, _ = await create_api_key(
        admin_engine,
        tenant,
        secret_key=test_settings.secret_key.get_secret_value(),
        scopes=["read"],
    )

    response = await _submit(client, plaintext, "k-scope")
    assert response.status_code == 403


async def test_blank_fields_and_unknown_fields_are_rejected(
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext = await _write_key(admin_engine, test_settings, tenant)

    blank = await _submit(client, plaintext, "k-blank", entity="   ")
    assert blank.status_code == 422

    unknown = await _submit(client, plaintext, "k-unknown", surprise="nope")
    assert unknown.status_code == 422

    async with admin_engine.connect() as connection:
        count = await connection.scalar(text("SELECT count(*) FROM facts"))
    assert count == 0
