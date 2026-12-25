"""Usage and traction statistics from the ``usage_events`` ledger."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import Principal, get_session, require_scope
from app.api.schemas import StatsResponse

router = APIRouter(tags=["stats"])


@router.get("/v1/stats", response_model=StatsResponse, summary="Usage and traction numbers")
async def stats(
    request: Request,
    days: int = Query(default=30, ge=1, le=365),
    principal: Principal = Depends(require_scope("read")),
    session: AsyncSession = Depends(get_session),
) -> StatsResponse:
    # Include events buffered by this and recent requests in the report.
    await request.app.state.usage.flush()
    until = datetime.now(UTC)
    since = until - timedelta(days=days)
    daily_since = until - timedelta(hours=24)

    row = (
        await session.execute(
            text(
                """
                SELECT
                    count(*) AS total_requests,
                    count(*) FILTER (WHERE endpoint = '/v1/facts') AS facts_added,
                    count(*) FILTER (WHERE endpoint = '/v1/query') AS queries,
                    count(*) FILTER (
                        WHERE endpoint LIKE '/v1/conflicts/%/resolve'
                    ) AS conflicts_resolved,
                    count(DISTINCT api_key_id) AS active_api_keys
                FROM usage_events
                WHERE tenant_id = :tenant_id AND ts >= :since
                """
            ),
            {"tenant_id": principal.tenant_id, "since": since},
        )
    ).one()
    dau = int(
        await session.scalar(
            text(
                """
                SELECT count(DISTINCT api_key_id)
                FROM usage_events
                WHERE tenant_id = :tenant_id AND ts >= :since
                """
            ),
            {"tenant_id": principal.tenant_id, "since": daily_since},
        )
        or 0
    )

    return StatsResponse(
        tenant_id=principal.tenant_id,
        days=days,
        since=since,
        until=until,
        dau=dau,
        active_api_keys=int(row.active_api_keys or 0),
        facts_added=int(row.facts_added or 0),
        queries=int(row.queries or 0),
        conflicts_resolved=int(row.conflicts_resolved or 0),
        total_requests=int(row.total_requests or 0),
    )
