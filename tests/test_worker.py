"""Worker behavior: activation, idempotency, recovery, ordering, retries."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.extractor import ExtractedFact, FakeExtractor, SourceFact
from app.core.config import Settings
from app.worker.worker import FactWorker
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


async def _submit(
    client: httpx.AsyncClient, plaintext: str, key: str, **overrides: Any
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "entity": "srv-1",
        "entity_type": "server",
        "attribute": "python_version",
        "value": "3.12",
        "raw_text": "srv-1 runs Python 3.12",
    }
    body.update(overrides)
    response = await client.post(
        "/v1/facts",
        json=body,
        headers={**auth_header(plaintext), "Idempotency-Key": key},
    )
    assert response.status_code == 202, response.text
    return response.json()


def _worker(
    app: object,
    settings: Settings,
    *,
    extractor: Any | None = None,
    consumer: str = "test-worker",
) -> FactWorker:
    return FactWorker(
        settings=settings,
        session_factory=app.state.session_factory,  # type: ignore[attr-defined]
        queue=app.state.queue,  # type: ignore[attr-defined]
        extractor=extractor or FakeExtractor(),
        consumer_name=consumer,
    )


async def _fact_status(admin_engine: AsyncEngine, fact_id: uuid.UUID) -> str:
    async with admin_engine.connect() as connection:
        return await connection.scalar(
            text("SELECT status FROM facts WHERE id = :id"), {"id": fact_id}
        )


async def _drain(worker: FactWorker, *, rounds: int = 40) -> None:
    for _ in range(rounds):
        if await worker.process_once() == 0:
            return


async def _until(predicate: Any, *, seconds: float = 5.0) -> bool:
    deadline = asyncio.get_running_loop().time() + seconds
    while asyncio.get_running_loop().time() < deadline:
        if await predicate():
            return True
        await asyncio.sleep(0.01)
    return False


async def test_submitted_fact_flows_to_active(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext = await _write_key(admin_engine, test_settings, tenant)
    submitted = await _submit(client, plaintext, "k-e2e")

    worker = _worker(app, test_settings)
    await worker.start()
    try:
        await _drain(worker)
    finally:
        await worker.stop()

    assert await _fact_status(admin_engine, uuid.UUID(submitted["fact_id"])) == "active"
    assert worker.stats.activated == 1


async def test_fact_without_raw_text_skips_the_extractor(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    class ExplodingExtractor(FakeExtractor):
        called = False

        async def extract(self, fact: SourceFact) -> ExtractedFact:
            self.called = True
            raise RuntimeError("must not be called")

    tenant = uuid.uuid4()
    plaintext = await _write_key(admin_engine, test_settings, tenant)
    submitted = await _submit(client, plaintext, "k-no-raw", raw_text=None)

    extractor = ExplodingExtractor()
    worker = _worker(app, test_settings, extractor=extractor)
    await worker.start()
    try:
        await _drain(worker)
    finally:
        await worker.stop()

    assert extractor.called is False
    assert await _fact_status(admin_engine, uuid.UUID(submitted["fact_id"])) == "active"


async def test_duplicate_delivery_is_a_no_op(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext = await _write_key(admin_engine, test_settings, tenant)
    submitted = await _submit(client, plaintext, "k-dup")

    async with admin_engine.connect() as connection:
        row = (
            await connection.execute(
                text("SELECT entity_id FROM facts WHERE id = :id"),
                {"id": uuid.UUID(submitted["fact_id"])},
            )
        ).one()

    queue = app.state.queue  # type: ignore[attr-defined]
    await queue.publish(
        tenant_id=tenant,
        entity_id=row.entity_id,
        fact_id=uuid.UUID(submitted["fact_id"]),
    )

    worker = _worker(app, test_settings)
    await worker.start()
    try:
        await _drain(worker)
    finally:
        await worker.stop()

    async with admin_engine.connect() as connection:
        count = await connection.scalar(text("SELECT count(*) FROM facts"))
    assert count == 1
    assert await _fact_status(admin_engine, uuid.UUID(submitted["fact_id"])) == "active"
    assert worker.stats.skipped >= 1


async def test_worker_recovers_messages_from_a_crashed_consumer(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext = await _write_key(admin_engine, test_settings, tenant)
    submitted = await _submit(client, plaintext, "k-crash")

    async with admin_engine.connect() as connection:
        entity_id = await connection.scalar(
            text("SELECT entity_id FROM facts WHERE id = :id"),
            {"id": uuid.UUID(submitted["fact_id"])},
        )

    queue = app.state.queue  # type: ignore[attr-defined]
    shard = queue.shard_for(entity_id)

    claimed = await queue.read(shard, "crashed-worker", count=1)
    assert len(claimed) == 1
    assert claimed[0][1]["fact_id"] == submitted["fact_id"]
    assert await queue.pending_count(shard) == 1

    worker = _worker(app, test_settings, consumer="recovered-worker")
    await worker.start()
    try:
        await _drain(worker)
    finally:
        await worker.stop()

    assert await _fact_status(admin_engine, uuid.UUID(submitted["fact_id"])) == "active"
    assert await queue.pending_count(shard) == 0
    async with admin_engine.connect() as connection:
        count = await connection.scalar(text("SELECT count(*) FROM facts"))
    assert count == 1


async def test_facts_for_one_entity_are_processed_in_order(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    class RecordingExtractor(FakeExtractor):
        def __init__(self) -> None:
            self.seen: list[Any] = []

        async def extract(self, fact: SourceFact) -> ExtractedFact:
            self.seen.append(fact.value)
            await asyncio.sleep(0.005)
            return await super().extract(fact)

    tenant = uuid.uuid4()
    plaintext = await _write_key(admin_engine, test_settings, tenant)
    base = datetime.now(UTC) - timedelta(minutes=5)
    submitted = [
        await _submit(
            client,
            plaintext,
            f"k-order-{index}",
            value=str(index),
            observed_at=(base + timedelta(seconds=index)).isoformat(),
        )
        for index in range(5)
    ]

    extractor = RecordingExtractor()
    worker = _worker(app, test_settings, extractor=extractor)
    await worker.start()
    try:
        await _drain(worker, rounds=30)
    finally:
        await worker.stop()

    assert extractor.seen == ["0", "1", "2", "3", "4"]
    statuses = [
        await _fact_status(admin_engine, uuid.UUID(fact["fact_id"]))
        for fact in submitted
    ]
    # Contradictions are resolved in order: only the newest current value wins.
    assert statuses == ["historical", "historical", "historical", "historical", "active"]


async def test_failures_retry_with_backoff_then_dead_letter(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    class FailingExtractor(FakeExtractor):
        async def extract(self, fact: SourceFact) -> ExtractedFact:
            raise RuntimeError("extractor unavailable")

    tenant = uuid.uuid4()
    plaintext = await _write_key(admin_engine, test_settings, tenant)
    submitted = await _submit(client, plaintext, "k-retry")

    async with admin_engine.connect() as connection:
        entity_id = await connection.scalar(
            text("SELECT entity_id FROM facts WHERE id = :id"),
            {"id": uuid.UUID(submitted["fact_id"])},
        )
    queue = app.state.queue  # type: ignore[attr-defined]
    shard = queue.shard_for(entity_id)

    worker = _worker(app, test_settings, extractor=FailingExtractor())
    await worker.start()
    try:
        await _drain(worker, rounds=20)
    finally:
        await worker.stop()

    assert await queue.dead_letter_count() == 1
    assert await queue.retry_backlog(shard) == 0
    assert await queue.pending_count(shard) == 0
    assert worker.stats.dead_lettered == 1
    assert await _fact_status(admin_engine, uuid.UUID(submitted["fact_id"])) == "pending"


async def test_extractor_mismatch_rejects_with_an_audit_row(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    class MismatchingExtractor(FakeExtractor):
        async def extract(self, fact: SourceFact) -> ExtractedFact:
            return ExtractedFact(
                entity=fact.entity,
                attribute=fact.attribute,
                value="9.9",
                context=fact.context,
                observed_at=datetime.now(UTC),
                confidence=0.9,
            )

    tenant = uuid.uuid4()
    plaintext = await _write_key(admin_engine, test_settings, tenant)
    submitted = await _submit(client, plaintext, "k-mismatch")

    worker = _worker(app, test_settings, extractor=MismatchingExtractor())
    await worker.start()
    try:
        await _drain(worker)
    finally:
        await worker.stop()

    fact_id = uuid.UUID(submitted["fact_id"])
    assert await _fact_status(admin_engine, fact_id) == "rejected"
    async with admin_engine.connect() as connection:
        decision = (
            await connection.execute(
                text(
                    "SELECT action, reason, method FROM decisions WHERE fact_id = :id"
                ),
                {"id": fact_id},
            )
        ).one()
    assert decision.action == "reject"
    assert decision.reason
    assert decision.method == "rule"


async def test_graceful_shutdown_finishes_the_in_flight_fact(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    class SlowExtractor(FakeExtractor):
        async def extract(self, fact: SourceFact) -> ExtractedFact:
            await asyncio.sleep(0.03)
            return await super().extract(fact)

    tenant = uuid.uuid4()
    plaintext = await _write_key(admin_engine, test_settings, tenant)

    worker = _worker(app, test_settings, extractor=SlowExtractor(), consumer="shutdown")
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop))
    try:
        submitted = await _submit(client, plaintext, "k-shutdown")
        fact_id = uuid.UUID(submitted["fact_id"])

        async def active() -> bool:
            return await _fact_status(admin_engine, fact_id) == "active"

        assert await _until(active)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=5)

    assert task.done()
    assert task.exception() is None
