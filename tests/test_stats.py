"""Stats endpoint aggregates the usage ledger."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.db.models import UsageEvent
from helpers import auth_header, create_api_key


async def _insert_events(
    admin_engine: AsyncEngine,
    *,
    tenant: uuid.UUID,
    key_one: uuid.UUID,
    key_two: uuid.UUID,
) -> None:
    now = datetime.now(UTC)
    async with AsyncSession(admin_engine, expire_on_commit=False) as session:
        async with session.begin():
            session.add_all(
                [
                    UsageEvent(
                        tenant_id=tenant,
                        api_key_id=key_one,
                        endpoint="/v1/facts",
                        ts=now - timedelta(hours=1),
                    ),
                    UsageEvent(
                        tenant_id=tenant,
                        api_key_id=key_one,
                        endpoint="/v1/query",
                        ts=now - timedelta(hours=2),
                    ),
                    UsageEvent(
                        tenant_id=tenant,
                        api_key_id=key_one,
                        endpoint="/v1/conflicts/00000000-0000-0000-0000-000000000000/resolve",
                        ts=now - timedelta(days=2),
                    ),
                    UsageEvent(
                        tenant_id=tenant,
                        api_key_id=key_two,
                        endpoint="/v1/facts",
                        ts=now - timedelta(days=3),
                    ),
                ]
            )


async def test_stats_reports_usage_from_the_ledger(
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext, key_one, _ = await create_api_key(
        admin_engine,
        tenant,
        secret_key=test_settings.secret_key.get_secret_value(),
        scopes=["read", "write"],
    )
    _, key_two, _ = await create_api_key(
        admin_engine,
        tenant,
        secret_key=test_settings.secret_key.get_secret_value(),
        scopes=["read"],
        name="second-key",
    )
    await _insert_events(
        admin_engine, tenant=tenant, key_one=key_one, key_two=key_two
    )

    response = await client.get(
        "/v1/stats", params={"days": 7}, headers=auth_header(plaintext)
    )
    assert response.status_code == 200, response.text
    stats = response.json()
    assert stats["tenant_id"] == str(tenant)
    assert stats["days"] == 7
    assert stats["facts_added"] == 2
    assert stats["queries"] == 1
    assert stats["conflicts_resolved"] == 1
    assert stats["active_api_keys"] == 2
    assert stats["dau"] == 1
    assert stats["total_requests"] >= 4

    one_day = await client.get(
        "/v1/stats", params={"days": 1}, headers=auth_header(plaintext)
    )
    assert one_day.status_code == 200
    recent = one_day.json()
    assert recent["facts_added"] == 1
    assert recent["queries"] == 1
    assert recent["conflicts_resolved"] == 0
    assert recent["active_api_keys"] == 1
