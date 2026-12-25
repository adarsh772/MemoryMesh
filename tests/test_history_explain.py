"""History and explanation read endpoints."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.worker.worker import FactWorker
from helpers import auth_header, create_api_key

T0 = datetime.now(UTC) - timedelta(hours=2)
T1 = datetime.now(UTC) - timedelta(hours=1)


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


def _worker(app: object, settings: Settings) -> FactWorker:
    from app.agents.extractor import FakeExtractor

    return FactWorker(
        settings=settings,
        session_factory=app.state.session_factory,  # type: ignore[attr-defined]
        queue=app.state.queue,  # type: ignore[attr-defined]
        extractor=FakeExtractor(),
        consumer_name=f"history-{uuid.uuid4().hex[:6]}",
        shards=[0, 1, 2, 3],
    )


async def _drain(worker: FactWorker) -> None:
    for _ in range(50):
        if await worker.process_once() == 0:
            return
    raise AssertionError("worker did not drain")


async def _submit(
    client: httpx.AsyncClient,
    plaintext: str,
    key: str,
    *,
    value: Any,
    observed_at: datetime,
) -> uuid.UUID:
    response = await client.post(
        "/v1/facts",
        json={
            "entity": "hist-srv",
            "entity_type": "server",
            "attribute": "python_version",
            "value": value,
            "source": "deploy",
            "observed_at": observed_at.isoformat(),
        },
        headers={**auth_header(plaintext), "Idempotency-Key": key},
    )
    assert response.status_code == 202, response.text
    return uuid.UUID(response.json()["fact_id"])


async def test_history_and_explain_expose_decisions_provenance_and_relations(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext = await _key(admin_engine, test_settings, tenant, ["read", "write"])
    worker = _worker(app, test_settings)
    await worker.start()
    old_id = await _submit(client, plaintext, "h-old", value="3.10", observed_at=T0)
    await _drain(worker)
    new_id = await _submit(client, plaintext, "h-new", value="3.12", observed_at=T1)
    await _drain(worker)

    by_name = await client.get(
        "/v1/entities/hist-srv/history", headers=auth_header(plaintext)
    )
    assert by_name.status_code == 200, by_name.text
    history = by_name.json()
    assert history["entity"]["name"] == "hist-srv"
    assert history["entity"]["type"] == "server"
    assert history["total"] == 2
    assert [fact["value"] for fact in history["facts"]] == ["3.10", "3.12"]
    assert [fact["status"] for fact in history["facts"]] == ["historical", "active"]
    assert history["facts"][0]["decisions"][0]["action"] == "accept"
    assert history["facts"][1]["decisions"][0]["action"] == "replace"
    assert history["facts"][1]["decisions"][0]["method"] == "rule"
    assert history["facts"][1]["relations"][0]["direction"] == "outgoing"
    assert history["facts"][1]["relations"][0]["type"] == "supersedes"
    assert history["facts"][0]["relations"][0]["direction"] == "incoming"

    by_id = await client.get(
        f"/v1/entities/{history['entity']['id']}/history",
        headers=auth_header(plaintext),
    )
    assert by_id.status_code == 200
    assert by_id.json()["total"] == 2

    old_explain = await client.get(
        f"/v1/facts/{old_id}/explain", headers=auth_header(plaintext)
    )
    assert old_explain.status_code == 200, old_explain.text
    old = old_explain.json()
    assert old["fact"]["status"] == "historical"
    assert old["decisions"][0]["action"] == "accept"
    assert len(old["provenance"]) == 1
    assert old["source"]["name"] == "deploy"
    assert old["source"]["reliability"] == 0.5
    assert old["relations"][0]["direction"] == "incoming"
    assert old["relations"][0]["other_fact_id"] == str(new_id)
    assert old["confidence"]["weights"] == {
        "source_reliability": 0.5,
        "recency": 0.3,
        "corroboration": 0.2,
    }
    assert old["confidence"]["source_reliability"] == 0.5
    assert old["confidence"]["corroborations"] == 1

    new_explain = await client.get(
        f"/v1/facts/{new_id}/explain", headers=auth_header(plaintext)
    )
    assert new_explain.status_code == 200
    new = new_explain.json()
    assert new["fact"]["status"] == "active"
    assert new["decisions"][0]["action"] == "replace"
    assert new["relations"][0]["direction"] == "outgoing"
    assert new["relations"][0]["other_fact_id"] == str(old_id)


async def test_history_and_explain_do_not_cross_tenants(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext = await _key(admin_engine, test_settings, tenant, ["read", "write"])
    worker = _worker(app, test_settings)
    await worker.start()
    fact_id = await _submit(client, plaintext, "iso-1", value="3.12", observed_at=T0)
    await _drain(worker)

    other = await _key(admin_engine, test_settings, uuid.uuid4(), ["read"])
    history = await client.get(
        "/v1/entities/hist-srv/history", headers=auth_header(other)
    )
    assert history.status_code == 404
    explain = await client.get(
        f"/v1/facts/{fact_id}/explain", headers=auth_header(other)
    )
    assert explain.status_code == 404
