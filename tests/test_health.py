"""Liveness and readiness probes."""

from __future__ import annotations

import httpx
import pytest


async def test_healthz_is_always_ok(client: httpx.AsyncClient) -> None:
    response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readyz_ok_when_dependencies_answer(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_redis(settings: object, deadline: float) -> str:
        return "ok"

    monkeypatch.setattr("app.api.routes.health._check_redis", fake_redis)

    response = await client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["checks"] == {"database": "ok", "redis": "ok"}


async def test_readyz_reports_unavailable_redis(client: httpx.AsyncClient) -> None:
    # test_settings points REDIS_URL at 127.0.0.1:1, which refuses connections.
    response = await client.get("/readyz")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unavailable"
    assert body["checks"]["database"] == "ok"
    assert body["checks"]["redis"] == "error"


async def test_request_id_is_echoed(client: httpx.AsyncClient) -> None:
    response = await client.get("/healthz", headers={"X-Request-ID": "req-abc"})
    assert response.headers["X-Request-ID"] == "req-abc"

    generated = await client.get("/healthz")
    assert generated.headers["X-Request-ID"]
