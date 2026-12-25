"""Chaos: a worker dies after committing a disposition but before acking.

The message stays pending. A second worker reclaims it and must observe that the
fact is no longer pending, skip it, and ack it without duplicating the decision.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.extractor import FakeExtractor
from app.core.config import Settings
from app.worker.worker import FactWorker
from helpers import auth_header, create_api_key


def _worker(app: object, settings: Settings, consumer: str) -> FactWorker:
    return FactWorker(
        settings=settings,
        session_factory=app.state.session_factory,  # type: ignore[attr-defined]
        queue=app.state.queue,  # type: ignore[attr-defined]
        extractor=FakeExtractor(),
        consumer_name=consumer,
        shards=[0, 1, 2, 3],
    )


async def test_worker_kill_after_commit_before_ack_has_no_duplicate(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
    monkeypatch: Any,
) -> None:
    tenant = uuid.uuid4()
    plaintext, _, _ = await create_api_key(
        admin_engine,
        tenant,
        secret_key=test_settings.secret_key.get_secret_value(),
        scopes=["read", "write"],
    )
    response = await client.post(
        "/v1/facts",
        json={
            "entity": "chaos-srv",
            "entity_type": "server",
            "attribute": "python_version",
            "value": "3.12",
            "raw_text": "chaos-srv runs Python 3.12",
        },
        headers={**auth_header(plaintext), "Idempotency-Key": "chaos-kill"},
    )
    assert response.status_code == 202, response.text
    fact_id = uuid.UUID(response.json()["fact_id"])

    async with admin_engine.connect() as connection:
        entity_id = await connection.scalar(
            text("SELECT entity_id FROM facts WHERE id = :id"), {"id": fact_id}
        )
    queue = app.state.queue  # type: ignore[attr-defined]
    shard = queue.shard_for(entity_id)

    worker_a = _worker(app, test_settings, "worker-a-killed")
    original_ack = queue.ack

    async def killed_ack(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("simulated worker kill before ack")

    monkeypatch.setattr(queue, "ack", killed_ack)
    await worker_a.start()
    try:
        with pytest.raises(RuntimeError, match="simulated worker kill"):
            await worker_a.process_once()
    finally:
        await worker_a.stop()

    async with admin_engine.connect() as connection:
        status = await connection.scalar(
            text("SELECT status FROM facts WHERE id = :id"), {"id": fact_id}
        )
    assert status == "active"
    assert await queue.pending_count(shard) == 1

    monkeypatch.setattr(queue, "ack", original_ack)
    worker_b = _worker(app, test_settings, "worker-b-recovery")
    await worker_b.start()
    try:
        for _ in range(20):
            if await worker_b.process_once() == 0:
                break
    finally:
        await worker_b.stop()

    async with admin_engine.connect() as connection:
        fact_count = await connection.scalar(
            text("SELECT count(*) FROM facts WHERE entity_id = :id"), {"id": entity_id}
        )
        decision_count = await connection.scalar(
            text("SELECT count(*) FROM decisions WHERE fact_id = :id"), {"id": fact_id}
        )
        status = await connection.scalar(
            text("SELECT status FROM facts WHERE id = :id"), {"id": fact_id}
        )

    assert fact_count == 1
    assert decision_count == 1, "recovered delivery must not duplicate the audit row"
    assert status == "active"
    assert await queue.pending_count(shard) == 0
    assert worker_b.stats.skipped == 1
