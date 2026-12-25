"""Concurrent contradiction resolution must converge to the serial outcome."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.extractor import FakeExtractor
from app.core.config import Settings
from app.worker.worker import FactWorker
from helpers import auth_header, create_api_key

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


async def _write_key(
    admin_engine: AsyncEngine, settings: Settings, tenant: uuid.UUID
) -> str:
    plaintext, _, _ = await create_api_key(
        admin_engine,
        tenant,
        secret_key=settings.secret_key.get_secret_value(),
        scopes=["write"],
    )
    return plaintext


async def _submit(
    client: httpx.AsyncClient, plaintext: str, *, value: str, observed_at: datetime
) -> uuid.UUID:
    response = await client.post(
        "/v1/facts",
        json={
            "entity": "srv-race",
            "entity_type": "server",
            "attribute": "python_version",
            "value": value,
            "observed_at": observed_at.isoformat(),
        },
        headers={**auth_header(plaintext), "Idempotency-Key": f"k-race-{value}"},
    )
    assert response.status_code == 202, response.text
    return uuid.UUID(response.json()["fact_id"])


async def _worker(app: object, settings: Settings, name: str) -> FactWorker:
    return FactWorker(
        settings=settings,
        session_factory=app.state.session_factory,  # type: ignore[attr-defined]
        queue=app.state.queue,  # type: ignore[attr-defined]
        extractor=FakeExtractor(),
        consumer_name=name,
        shards=[0, 1, 2, 3],
    )


def _fields(tenant: uuid.UUID, fact_id: uuid.UUID) -> dict[str, Any]:
    return {
        "tenant_id": str(tenant),
        "fact_id": str(fact_id),
        "entity_id": str(uuid.uuid4()),
    }


async def _statuses(
    admin_engine: AsyncEngine, fact_ids: list[uuid.UUID]
) -> dict[str, tuple[str, bool]]:
    async with admin_engine.connect() as connection:
        rows = (
            await connection.execute(
                text(
                    "SELECT value #>> '{}' AS value, status, valid_to IS NULL AS current "
                    "FROM facts WHERE id = ANY(:ids)"
                ),
                {"ids": fact_ids},
            )
        ).all()
        return {row.value: (row.status, row.current) for row in rows}


async def _seed_facts(
    client: httpx.AsyncClient, plaintext: str
) -> list[tuple[str, uuid.UUID]]:
    base = NOW - timedelta(hours=1)
    return [
        (
            str(index),
            await _submit(
                client,
                plaintext,
                value=str(index),
                observed_at=base + timedelta(seconds=index),
            ),
        )
        for index in range(5)
    ]


async def test_concurrent_resolution_matches_serial_result(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    serial_tenant = uuid.uuid4()
    serial_key = await _write_key(admin_engine, test_settings, serial_tenant)
    serial_facts = await _seed_facts(client, serial_key)

    serial_worker = await _worker(app, test_settings, "serial")
    for _, fact_id in serial_facts:
        await serial_worker._process(_fields(serial_tenant, fact_id))
    await serial_worker.aclose()

    concurrent_tenant = uuid.uuid4()
    concurrent_key = await _write_key(admin_engine, test_settings, concurrent_tenant)
    concurrent_facts = await _seed_facts(client, concurrent_key)

    worker_a = await _worker(app, test_settings, "concurrent-a")
    worker_b = await _worker(app, test_settings, "concurrent-b")
    try:
        await asyncio.gather(
            *(
                (worker_a if index % 2 == 0 else worker_b)._process(
                    _fields(concurrent_tenant, fact_id)
                )
                for index, (_, fact_id) in enumerate(concurrent_facts)
            )
        )
    finally:
        await worker_a.aclose()
        await worker_b.aclose()

    serial_state = await _statuses(admin_engine, [fact for _, fact in serial_facts])
    concurrent_state = await _statuses(
        admin_engine, [fact for _, fact in concurrent_facts]
    )
    assert serial_state == concurrent_state
    assert concurrent_state["4"] == ("active", True)
    for value in ("0", "1", "2", "3"):
        assert concurrent_state[value][0] == "historical"
        assert concurrent_state[value][1] is False

    # Exactly one current active fact survives in each run.
    for tenant in (serial_tenant, concurrent_tenant):
        async with admin_engine.connect() as connection:
            current = await connection.scalar(
                text(
                    "SELECT count(*) FROM facts WHERE tenant_id = :tenant "
                    "AND status = 'active' AND valid_to IS NULL"
                ),
                {"tenant": tenant},
            )
        assert current == 1
