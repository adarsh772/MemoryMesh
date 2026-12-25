"""Authenticated diagnostic endpoint.

Proves end-to-end that the API key resolves to a tenant and that the request
transaction runs under that tenant's RLS context.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import Principal, get_session, require_scope

router = APIRouter(tags=["system"])


class WhoAmI(BaseModel):
    tenant_id: uuid.UUID
    key_id: uuid.UUID
    scopes: list[str]
    db_tenant_id: uuid.UUID


@router.get("/v1/whoami", response_model=WhoAmI, summary="Resolved identity for this API key")
async def whoami(
    principal: Principal = Depends(require_scope("read")),
    session: AsyncSession = Depends(get_session),
) -> WhoAmI:
    db_tenant = await session.scalar(text("SELECT current_setting('app.tenant_id')::uuid"))
    return WhoAmI(
        tenant_id=principal.tenant_id,
        key_id=principal.key_id,
        scopes=list(principal.scopes),
        db_tenant_id=db_tenant,
    )
