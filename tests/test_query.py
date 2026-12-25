"""Temporal query, context filters, read cache, and the no-LLM read path."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.classifier import LLMClassifier
from app.agents.llm_extractor import LLMExtractor
from app.core.config import Settings
from app.core.embedding import OpenAIEmbedder
from app.worker.worker import FactWorker
from helpers import auth_header, create_api_key

NOW = datetime.now(UTC)
T0 = NOW - timedelta(hours=3)
T1 = NOW - timedelta(hours=2)
T2 = NOW - timedelta(hours=1)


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


async def _submit(
    client: httpx.AsyncClient,
    plaintext: str,
    key: str,
    *,
    value: Any,
    observed_at: datetime,
    **overrides: Any,
) -> uuid.UUID:
    body: dict[str, Any] = {
        "entity": "query-srv",
        "entity_type": "server",
        "attribute": "python_version",
        "value": value,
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


def _worker(app: object, settings: Settings) -> FactWorker:
    from app.agents.extractor import FakeExtractor

    return FactWorker(
        settings=settings,
        session_factory=app.state.session_factory,  # type: ignore[attr-defined]
        queue=app.state.queue,  # type: ignore[attr-defined]
        extractor=FakeExtractor(),
        consumer_name=f"query-{uuid.uuid4().hex[:6]}",
        shards=[0, 1, 2, 3],
    )


async def _drain(worker: FactWorker, *, rounds: int = 50) -> None:
    for _ in range(rounds):
        if await worker.process_once() == 0:
            return
    raise AssertionError("worker did not drain")


async def _query(
    client: httpx.AsyncClient,
    plaintext: str,
    *,
    as_of: datetime | None = None,
    context: dict[str, Any] | None = None,
    attribute: str = "python_version",
) -> dict[str, Any]:
    params: dict[str, str] = {"entity": "query-srv", "attribute": attribute}
    if as_of is not None:
        params["as_of"] = as_of.isoformat()
    if context is not None:
        import json

        params["context"] = json.dumps(context)
    response = await client.get(
        "/v1/query", params=params, headers=auth_header(plaintext)
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_point_in_time_returns_old_before_replace_and_new_after(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext = await _key(admin_engine, test_settings, tenant, ["read", "write"])
    worker = _worker(app, test_settings)
    await worker.start()

    old_id = await _submit(client, plaintext, "q-old", value="3.10", observed_at=T0)
    await _drain(worker)

    before = await _query(client, plaintext, as_of=T0 + timedelta(minutes=10))
    assert [fact["value"] for fact in before["facts"]] == ["3.10"]
    assert before["entity"]["name"] == "query-srv"

    new_id = await _submit(client, plaintext, "q-new", value="3.12", observed_at=T1)
    await _drain(worker)

    historical = await _query(client, plaintext, as_of=T0 + timedelta(minutes=10))
    assert [fact["value"] for fact in historical["facts"]] == ["3.10"]
    assert historical["facts"][0]["id"] == str(old_id)
    assert historical["facts"][0]["status"] == "historical"
    assert historical["facts"][0]["valid_to"] is not None

    after = await _query(client, plaintext, as_of=T1 + timedelta(minutes=10))
    assert [fact["value"] for fact in after["facts"]] == ["3.12"]
    assert after["facts"][0]["id"] == str(new_id)
    assert after["facts"][0]["status"] == "active"

    current = await _query(client, plaintext)
    assert [fact["value"] for fact in current["facts"]] == ["3.12"]
    assert current["cached"] is False


async def test_context_filter_and_cache_invalidation_after_replace(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext = await _key(admin_engine, test_settings, tenant, ["read", "write"])
    worker = _worker(app, test_settings)
    await worker.start()

    await _submit(
        client,
        plaintext,
        "ctx-prod",
        value="3.12",
        observed_at=T0,
        context={"env": "prod"},
    )
    await _drain(worker)
    await _submit(
        client,
        plaintext,
        "ctx-staging",
        value="3.11",
        observed_at=T1,
        context={"env": "staging"},
    )
    await _drain(worker)

    all_contexts = await _query(client, plaintext)
    assert len(all_contexts["facts"]) == 2
    assert all_contexts["cached"] is False

    cached = await _query(client, plaintext)
    assert cached["cached"] is True
    assert len(cached["facts"]) == 2

    prod = await _query(client, plaintext, context={"env": "prod"})
    assert [fact["value"] for fact in prod["facts"]] == ["3.12"]

    await _submit(
        client,
        plaintext,
        "ctx-prod-new",
        value="3.13",
        observed_at=T2,
        context={"env": "prod"},
    )
    await _drain(worker)

    refreshed = await _query(client, plaintext, context={"env": "prod"})
    assert refreshed["cached"] is False, "replace must invalidate the entity cache"
    assert [fact["value"] for fact in refreshed["facts"]] == ["3.13"]

    staging = await _query(client, plaintext, context={"env": "staging"})
    assert [fact["value"] for fact in staging["facts"]] == ["3.11"]

    past = await _query(
        client,
        plaintext,
        as_of=datetime.now(UTC) - timedelta(minutes=1),
        context={"env": "prod"},
    )
    assert past["cached"] is False
    assert [fact["value"] for fact in past["facts"]] == ["3.13"]


async def test_cache_signature_rejects_stale_entry_when_invalidation_is_missed(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
    monkeypatch: object,
) -> None:
    tenant = uuid.uuid4()
    plaintext = await _key(admin_engine, test_settings, tenant, ["read", "write"])
    worker = _worker(app, test_settings)
    await worker.start()
    await _submit(client, plaintext, "sig-1", value="3.12", observed_at=T0)

    # Cache an empty current answer while the fact is still pending.
    before = await _query(client, plaintext)
    assert before["facts"] == []
    assert before["cached"] is False

    async def _skip_invalidation(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(  # type: ignore[attr-defined]
        "app.worker.worker.invalidate_fact_cache", _skip_invalidation
    )
    await _drain(worker)

    # The database signature changed (pending -> active), so the stale cache
    # entry cannot be served even though the worker's delete was skipped.
    after = await _query(client, plaintext)
    assert after["cached"] is False
    assert [fact["value"] for fact in after["facts"]] == ["3.12"]

    cached = await _query(client, plaintext)
    assert cached["cached"] is True
    assert [fact["value"] for fact in cached["facts"]] == ["3.12"]


async def test_query_does_not_call_any_llm_or_embedding_model(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: AsyncEngine,
    test_settings: Settings,
    monkeypatch: object,
) -> None:
    tenant = uuid.uuid4()
    plaintext = await _key(admin_engine, test_settings, tenant, ["read", "write"])
    worker = _worker(app, test_settings)
    await worker.start()
    await _submit(client, plaintext, "no-llm", value="3.12", observed_at=T0)
    await _drain(worker)

    async def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("the read path attempted an LLM or network POST")

    monkeypatch.setattr(httpx.AsyncClient, "post", boom)  # type: ignore[attr-defined]
    monkeypatch.setattr(LLMExtractor, "extract", boom)  # type: ignore[attr-defined]
    monkeypatch.setattr(LLMClassifier, "classify", boom)  # type: ignore[attr-defined]
    monkeypatch.setattr(OpenAIEmbedder, "embed", boom)  # type: ignore[attr-defined]

    result = await _query(client, plaintext, as_of=T0 + timedelta(minutes=5))
    assert [fact["value"] for fact in result["facts"]] == ["3.12"]
