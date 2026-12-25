"""End-to-end contradiction scenarios: rules, audit, provenance, review API."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.classifier import StaticClassifier
from app.agents.extractor import FakeExtractor
from app.core.cache import conflicts_cache_key, entity_cache_key
from app.core.config import Settings
from app.db.models import Source
from app.worker.worker import FactWorker
from helpers import auth_header, create_api_key

NOW = datetime.now(UTC)


async def _key(
    admin_engine: AsyncEngine,
    settings: Settings,
    tenant: uuid.UUID,
    scopes: list[str],
) -> str:
    plaintext, _, _ = await create_api_key(
        admin_engine,
        tenant,
        secret_key=settings.secret_key.get_secret_value(),
        scopes=scopes,
    )
    return plaintext


async def _seed_source(
    admin_engine: AsyncEngine,
    tenant: uuid.UUID,
    name: str,
    reliability: float,
) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession

    async with AsyncSession(admin_engine, expire_on_commit=False) as session:
        async with session.begin():
            session.add(
                Source(
                    tenant_id=tenant,
                    name=name,
                    type="api",
                    reliability=reliability,
                )
            )


async def _submit(
    client: httpx.AsyncClient,
    plaintext: str,
    key: str,
    *,
    observed_at: datetime,
    **overrides: Any,
) -> uuid.UUID:
    body: dict[str, Any] = {
        "entity": "srv-1",
        "entity_type": "server",
        "attribute": "python_version",
        "value": "3.12",
        "observed_at": observed_at.isoformat(),
    }
    body.update(overrides)
    response = await client.post(
        "/v1/facts",
        json=body,
        headers={**auth_header(plaintext), "Idempotency-Key": key},
    )
    assert response.status_code == 202, response.text
    return uuid.UUID(response.json()["fact_id"])


def _worker(
    app: object,
    settings: Settings,
    classifier: Any | None = None,
) -> FactWorker:
    return FactWorker(
        settings=settings,
        session_factory=app.state.session_factory,  # type: ignore[attr-defined]
        queue=app.state.queue,  # type: ignore[attr-defined]
        extractor=FakeExtractor(),
        classifier=classifier,
        consumer_name=f"test-{uuid.uuid4().hex[:6]}",
        shards=[0, 1, 2, 3],
    )


async def _drain(worker: FactWorker, *, rounds: int = 50) -> None:
    for _ in range(rounds):
        if await worker.process_once() == 0:
            return


async def _state(admin_engine: AsyncEngine, fact_id: uuid.UUID) -> dict[str, Any]:
    async with admin_engine.connect() as connection:
        row = (
            await connection.execute(
                text(
                    "SELECT status, valid_to, confidence, attribute_embedding "
                    "FROM facts WHERE id = :id"
                ),
                {"id": fact_id},
            )
        ).one()
        return dict(row._mapping)


async def _decisions(
    admin_engine: AsyncEngine, fact_id: uuid.UUID
) -> list[dict[str, Any]]:
    async with admin_engine.connect() as connection:
        rows = (
            await connection.execute(
                text(
                    "SELECT action, reason, method, model FROM decisions "
                    "WHERE fact_id = :id ORDER BY created_at"
                ),
                {"id": fact_id},
            )
        ).all()
        return [dict(row._mapping) for row in rows]


async def _provenance(
    admin_engine: AsyncEngine, fact_id: uuid.UUID
) -> list[dict[str, Any]]:
    async with admin_engine.connect() as connection:
        rows = (
            await connection.execute(
                text(
                    "SELECT fact_id, contributing_fact_id, source_id, method, confidence "
                    "FROM fact_provenance WHERE fact_id = :id ORDER BY created_at"
                ),
                {"id": fact_id},
            )
        ).all()
        return [dict(row._mapping) for row in rows]


async def _relation(
    admin_engine: AsyncEngine, from_fact_id: uuid.UUID, to_fact_id: uuid.UUID
) -> dict[str, Any] | None:
    async with admin_engine.connect() as connection:
        row = (
            await connection.execute(
                text(
                    "SELECT type FROM relations WHERE from_fact_id = :from_id "
                    "AND to_fact_id = :to_id"
                ),
                {"from_id": from_fact_id, "to_id": to_fact_id},
            )
        ).one_or_none()
        return None if row is None else dict(row._mapping)


async def test_python_310_to_312_replaces_with_explainable_audit(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    write_key = await _key(admin_engine, test_settings, tenant, ["write"])
    t0 = NOW - timedelta(hours=2)
    t1 = NOW - timedelta(hours=1)

    old_id = await _submit(client, write_key, "k-310", observed_at=t0, value="3.10")
    worker = _worker(app, test_settings)
    await worker.start()
    try:
        await _drain(worker)
        new_id = await _submit(client, write_key, "k-312", observed_at=t1, value="3.12")
        await _drain(worker)
    finally:
        await worker.stop()

    old = await _state(admin_engine, old_id)
    new = await _state(admin_engine, new_id)
    assert old["status"] == "historical"
    assert old["valid_to"] is not None
    assert new["status"] == "active"
    assert new["valid_to"] is None
    assert new["attribute_embedding"] is not None

    assert await _relation(admin_engine, new_id, old_id) == {"type": "supersedes"}
    assert [item["action"] for item in await _decisions(admin_engine, old_id)] == ["accept"]
    new_decisions = await _decisions(admin_engine, new_id)
    assert [item["action"] for item in new_decisions] == ["replace"]
    assert new_decisions[0]["method"] == "rule"
    assert old_id.hex in new_decisions[0]["reason"] or str(old_id) in new_decisions[0]["reason"]

    for fact_id in (old_id, new_id):
        provenance = await _provenance(admin_engine, fact_id)
        assert len(provenance) == 1
        assert provenance[0]["method"] == "rule"


async def test_duplicate_value_merges_provenance_and_raises_confidence(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    write_key = await _key(admin_engine, test_settings, tenant, ["write"])
    await _seed_source(admin_engine, tenant, "cmdb", 0.9)
    await _seed_source(admin_engine, tenant, "agent-a", 0.8)

    t0 = NOW - timedelta(hours=2)
    t1 = NOW - timedelta(hours=1)
    survivor = await _submit(
        client, write_key, "k-merge-a", observed_at=t0, value="3.12", source="cmdb"
    )
    worker = _worker(app, test_settings)
    await worker.start()
    try:
        await _drain(worker)
        confidence_before = (await _state(admin_engine, survivor))["confidence"]
        duplicate = await _submit(
            client,
            write_key,
            "k-merge-b",
            observed_at=t1,
            value="3.12",
            source="agent-a",
        )
        await _drain(worker)
    finally:
        await worker.stop()

    assert (await _state(admin_engine, survivor))["status"] == "active"
    duplicate_state = await _state(admin_engine, duplicate)
    assert duplicate_state["status"] == "historical"
    assert duplicate_state["valid_to"] is not None

    provenance = await _provenance(admin_engine, survivor)
    assert len(provenance) == 2
    assert provenance[1]["contributing_fact_id"] == duplicate
    assert provenance[1]["method"] == "rule"
    assert (await _state(admin_engine, survivor))["confidence"] > confidence_before
    assert [item["action"] for item in await _decisions(admin_engine, duplicate)] == ["merge"]


async def test_older_observation_is_retained_as_historical(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    write_key = await _key(admin_engine, test_settings, tenant, ["write"])
    await _seed_source(admin_engine, tenant, "very-trusted", 0.99)

    newer = await _submit(
        client, write_key, "k-newer", observed_at=NOW - timedelta(minutes=30), value="3.12"
    )
    worker = _worker(app, test_settings)
    await worker.start()
    try:
        await _drain(worker)
        older = await _submit(
            client,
            write_key,
            "k-older",
            observed_at=NOW - timedelta(days=2),
            value="3.10",
            source="very-trusted",
        )
        await _drain(worker)
    finally:
        await worker.stop()

    assert (await _state(admin_engine, newer))["status"] == "active"
    older_state = await _state(admin_engine, older)
    assert older_state["status"] == "historical"
    assert older_state["valid_to"] is not None
    assert await _relation(admin_engine, newer, older) == {"type": "supersedes"}
    decisions = await _decisions(admin_engine, older)
    assert [item["action"] for item in decisions] == ["historical"]


async def test_low_reliability_rumor_is_rejected_and_trusted_fact_stays(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    write_key = await _key(admin_engine, test_settings, tenant, ["write"])
    await _seed_source(admin_engine, tenant, "cmdb", 0.95)
    await _seed_source(admin_engine, tenant, "rumor", 0.05)

    trusted = await _submit(
        client,
        write_key,
        "k-trusted",
        observed_at=NOW - timedelta(hours=2),
        value="3.12",
        source="cmdb",
    )
    worker = _worker(app, test_settings)
    await worker.start()
    try:
        await _drain(worker)
        rumor = await _submit(
            client,
            write_key,
            "k-rumor",
            observed_at=NOW,
            value="4.0",
            source="rumor",
        )
        await _drain(worker)
    finally:
        await worker.stop()

    assert (await _state(admin_engine, trusted))["status"] == "active"
    assert (await _state(admin_engine, rumor))["status"] == "rejected"
    decision = (await _decisions(admin_engine, rumor))[0]
    assert decision["action"] == "reject"
    assert "below the acceptance floor" in decision["reason"]
    assert await _relation(admin_engine, rumor, trusted) is None


async def test_staging_and_production_coexist(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    write_key = await _key(admin_engine, test_settings, tenant, ["write"])

    prod = await _submit(
        client,
        write_key,
        "k-prod",
        observed_at=NOW - timedelta(hours=2),
        value="3.12",
        context={"env": "prod"},
    )
    worker = _worker(app, test_settings)
    await worker.start()
    try:
        await _drain(worker)
        staging = await _submit(
            client,
            write_key,
            "k-staging",
            observed_at=NOW - timedelta(hours=1),
            value="3.10",
            context={"env": "staging"},
        )
        await _drain(worker)
    finally:
        await worker.stop()

    assert (await _state(admin_engine, prod))["status"] == "active"
    assert (await _state(admin_engine, staging))["status"] == "active"
    assert await _relation(admin_engine, staging, prod) == {"type": "contradicts"}
    assert [item["action"] for item in await _decisions(admin_engine, staging)] == ["coexist"]


async def test_fuzzy_attribute_opens_review_and_human_override_is_audited(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    write_key = await _key(admin_engine, test_settings, tenant, ["write"])
    read_key = await _key(admin_engine, test_settings, tenant, ["read"])

    existing = await _submit(
        client,
        write_key,
        "k-fuzzy-old",
        observed_at=NOW - timedelta(hours=2),
        attribute="python version",
        value="3.10",
    )
    worker = _worker(app, test_settings)
    await worker.start()
    try:
        await _drain(worker)
        incoming = await _submit(
            client,
            write_key,
            "k-fuzzy-new",
            observed_at=NOW - timedelta(hours=1),
            attribute="python_version",
            value="3.11",
        )
        await _drain(worker)
    finally:
        await worker.stop()

    assert (await _state(admin_engine, existing))["status"] == "active"
    assert (await _state(admin_engine, incoming))["status"] == "disputed"

    listed = await client.get("/v1/conflicts", headers=auth_header(read_key))
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["status"] == "open"
    assert item["entity"] == "srv-1"
    assert item["incoming"]["id"] == str(incoming)
    assert item["existing"]["id"] == str(existing)
    assert "fuzzy attribute match" in item["reason"]

    other_tenant = await _key(admin_engine, test_settings, uuid.uuid4(), ["read"])
    hidden = await client.get("/v1/conflicts", headers=auth_header(other_tenant))
    assert hidden.status_code == 200
    assert hidden.json()["total"] == 0

    resolved = await client.post(
        f"/v1/conflicts/{item['id']}/resolve",
        json={"action": "replace", "reason": "same attribute, normalize punctuation"},
        headers=auth_header(write_key),
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["resolution"] == "replace"

    assert (await _state(admin_engine, incoming))["status"] == "active"
    assert (await _state(admin_engine, existing))["status"] == "historical"
    human = (await _decisions(admin_engine, incoming))[-1]
    assert human["action"] == "replace"
    assert human["method"] == "human"
    assert "human override" in human["reason"]
    provenance = await _provenance(admin_engine, incoming)
    assert len(provenance) == 1
    assert provenance[0]["fact_id"] == incoming
    assert provenance[0]["contributing_fact_id"] is None

    again = await client.post(
        f"/v1/conflicts/{item['id']}/resolve",
        json={"action": "coexist", "reason": "try again"},
        headers=auth_header(write_key),
    )
    assert again.status_code == 409

    resolved_list = await client.get(
        "/v1/conflicts?status=resolved", headers=auth_header(read_key)
    )
    assert resolved_list.status_code == 200
    assert resolved_list.json()["total"] == 1


async def test_resolution_invalidates_related_cache_keys(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    write_key = await _key(admin_engine, test_settings, tenant, ["write"])
    first = await _submit(
        client,
        write_key,
        "k-cache-1",
        observed_at=NOW - timedelta(hours=2),
        value="3.10",
    )
    worker = _worker(app, test_settings)
    await worker.start()
    try:
        await _drain(worker)
        async with admin_engine.connect() as connection:
            entity_id = await connection.scalar(
                text("SELECT entity_id FROM facts WHERE id = :id"), {"id": first}
            )
        redis = app.state.queue.redis  # type: ignore[attr-defined]
        await redis.set(entity_cache_key(tenant, entity_id), "stale")
        await redis.set(conflicts_cache_key(tenant), "stale")

        await _submit(
            client,
            write_key,
            "k-cache-2",
            observed_at=NOW - timedelta(hours=1),
            value="3.12",
        )
        await _drain(worker)
    finally:
        await worker.stop()

    assert await redis.get(entity_cache_key(tenant, entity_id)) is None
    assert await redis.get(conflicts_cache_key(tenant)) is None


async def test_stale_conflict_cannot_activate_over_newer_truth_but_can_be_rejected(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    write_key = await _key(admin_engine, test_settings, tenant, ["write"])

    existing = await _submit(
        client,
        write_key,
        "k-stale-old",
        observed_at=NOW - timedelta(hours=3),
        attribute="python version",
        value="3.10",
        entity="srv-stale",
    )
    worker = _worker(app, test_settings)
    await worker.start()
    try:
        await _drain(worker)
        incoming = await _submit(
            client,
            write_key,
            "k-stale-review",
            observed_at=NOW - timedelta(hours=2),
            attribute="python_version",
            value="3.11",
            entity="srv-stale",
        )
        await _drain(worker)

        # A newer exact-attribute fact supersedes the reviewed fact while the
        # human is still looking at the old conflict.
        newer = await _submit(
            client,
            write_key,
            "k-stale-new",
            observed_at=NOW - timedelta(hours=1),
            attribute="python version",
            value="3.12",
            entity="srv-stale",
        )
        await _drain(worker)
    finally:
        await worker.stop()

    assert (await _state(admin_engine, newer))["status"] == "active"
    assert (await _state(admin_engine, existing))["status"] == "historical"

    listed = await client.get("/v1/conflicts", headers=auth_header(write_key))
    item = next(
        conflict
        for conflict in listed.json()["items"]
        if conflict["incoming"]["id"] == str(incoming)
    )
    stale = await client.post(
        f"/v1/conflicts/{item['id']}/resolve",
        json={"action": "replace", "reason": "old review"},
        headers=auth_header(write_key),
    )
    assert stale.status_code == 409
    assert "stale" in stale.json()["detail"]

    rejected = await client.post(
        f"/v1/conflicts/{item['id']}/resolve",
        json={"action": "reject", "reason": "superseded by a newer exact fact"},
        headers=auth_header(write_key),
    )
    assert rejected.status_code == 200, rejected.text
    assert (await _state(admin_engine, incoming))["status"] == "rejected"
    assert (await _state(admin_engine, newer))["status"] == "active"


async def test_ambiguous_pair_uses_classifier_and_low_confidence_defers(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    write_key = await _key(admin_engine, test_settings, tenant, ["write"])
    await _seed_source(admin_engine, tenant, "cmdb", 0.95)

    existing = await _submit(
        client,
        write_key,
        "k-ambiguous-old",
        observed_at=NOW - timedelta(hours=2),
        value="3.10",
        source="cmdb",
    )
    worker = _worker(app, test_settings)
    await worker.start()
    try:
        await _drain(worker)
        incoming = await _submit(
            client,
            write_key,
            "k-ambiguous-new",
            observed_at=NOW - timedelta(hours=1),
            value="3.12",
        )
        await _drain(worker)
    finally:
        await worker.stop()

    assert (await _state(admin_engine, existing))["status"] == "active"
    assert (await _state(admin_engine, incoming))["status"] == "disputed"
    decision = (await _decisions(admin_engine, incoming))[0]
    assert decision["action"] == "defer"
    assert "lower source reliability" in decision["reason"]

    # Same shape, but a confident classifier resolves it rather than deferring.
    other = uuid.uuid4()
    other_key = await _key(admin_engine, test_settings, other, ["write"])
    await _seed_source(admin_engine, other, "cmdb", 0.95)
    existing2 = await _submit(
        client,
        other_key,
        "k-resolved-old",
        observed_at=NOW - timedelta(hours=2),
        value="3.10",
        source="cmdb",
        entity="srv-2",
    )
    classifier = StaticClassifier(action="replace", confidence=0.9, reason="newer wins")
    worker2 = _worker(app, test_settings, classifier=classifier)
    await worker2.start()
    try:
        await _drain(worker2)
        incoming2 = await _submit(
            client,
            other_key,
            "k-resolved-new",
            observed_at=NOW - timedelta(hours=1),
            value="3.12",
            entity="srv-2",
        )
        await _drain(worker2)
    finally:
        await worker2.stop()

    assert (await _state(admin_engine, existing2))["status"] == "historical"
    assert (await _state(admin_engine, incoming2))["status"] == "active"
    resolved_decision = (await _decisions(admin_engine, incoming2))[0]
    assert resolved_decision["action"] == "replace"
    assert resolved_decision["method"] == "llm"
    assert resolved_decision["model"] == "static"


async def test_low_confidence_classifier_defers_with_llm_method(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    write_key = await _key(admin_engine, test_settings, tenant, ["write"])
    await _seed_source(admin_engine, tenant, "cmdb", 0.95)

    existing = await _submit(
        client,
        write_key,
        "k-lowconf-old",
        observed_at=NOW - timedelta(hours=2),
        value="3.10",
        source="cmdb",
    )
    classifier = StaticClassifier(action="replace", confidence=0.2)
    worker = _worker(app, test_settings, classifier=classifier)
    await worker.start()
    try:
        await _drain(worker)
        incoming = await _submit(
            client,
            write_key,
            "k-lowconf-new",
            observed_at=NOW - timedelta(hours=1),
            value="3.12",
        )
        await _drain(worker)
    finally:
        await worker.stop()

    assert (await _state(admin_engine, existing))["status"] == "active"
    assert (await _state(admin_engine, incoming))["status"] == "disputed"
    decision = (await _decisions(admin_engine, incoming))[0]
    assert decision["action"] == "defer"
    assert decision["method"] == "llm"
    assert "below" in decision["reason"]


async def test_source_reliability_drives_confidence(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    write_key = await _key(admin_engine, test_settings, tenant, ["write"])
    await _seed_source(admin_engine, tenant, "trusted", 0.95)
    await _seed_source(admin_engine, tenant, "weak", 0.25)

    trusted = await _submit(
        client,
        write_key,
        "k-conf-trusted",
        observed_at=NOW - timedelta(minutes=10),
        value="3.12",
        source="trusted",
        entity="srv-trusted",
    )
    weak = await _submit(
        client,
        write_key,
        "k-conf-weak",
        observed_at=NOW - timedelta(minutes=10),
        value="3.12",
        source="weak",
        entity="srv-weak",
    )
    worker = _worker(app, test_settings)
    await worker.start()
    try:
        await _drain(worker)
    finally:
        await worker.stop()

    trusted_confidence = (await _state(admin_engine, trusted))["confidence"]
    weak_confidence = (await _state(admin_engine, weak))["confidence"]
    assert trusted_confidence > weak_confidence
    assert 0 <= weak_confidence <= trusted_confidence <= 1
