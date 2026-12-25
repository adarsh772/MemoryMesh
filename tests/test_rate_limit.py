"""Per-API-key rate limiting returns 429 with Retry-After."""

from __future__ import annotations

import uuid

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.main import create_app
from helpers import auth_header, create_api_key


async def test_rate_limit_is_per_key_and_returns_retry_after(
    test_settings: Settings,
    fake_redis: object,
    admin_engine: AsyncEngine,
) -> None:
    settings = test_settings.model_copy(
        update={"rate_limit_requests": 2, "rate_limit_window_seconds": 60}
    )
    application = create_app(settings, redis_client=fake_redis)  # type: ignore[arg-type]
    tenant = uuid.uuid4()
    first_key, _, _ = await create_api_key(
        admin_engine,
        tenant,
        secret_key=settings.secret_key.get_secret_value(),
        scopes=["read"],
    )
    second_key, _, _ = await create_api_key(
        admin_engine,
        tenant,
        secret_key=settings.secret_key.get_secret_value(),
        scopes=["read"],
        name="spare-key",
    )

    transport = httpx.ASGITransport(app=application)
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as http:
            for _ in range(2):
                allowed = await http.get(
                    "/v1/whoami", headers=auth_header(first_key)
                )
                assert allowed.status_code == 200, allowed.text

            limited = await http.get("/v1/whoami", headers=auth_header(first_key))
            assert limited.status_code == 429
            assert limited.json()["detail"] == "rate limit exceeded"
            retry_after = limited.headers.get("Retry-After")
            assert retry_after is not None
            assert 1 <= int(retry_after) <= 60

            other = await http.get("/v1/whoami", headers=auth_header(second_key))
            assert other.status_code == 200, other.text
    finally:
        await application.state.engine.dispose()
