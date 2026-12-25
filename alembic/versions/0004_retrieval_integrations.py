"""Retrieval and integration indexes.

Revision ID: 0004_retrieval_integrations
Revises: 0003_contradiction_engine
Create Date: 2026-12-12
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0004_retrieval_integrations"
down_revision: str | None = "0003_contradiction_engine"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Entity lookup by name/type without scanning the tenant's entities.
    op.create_index("ix_entities_tenant_name", "entities", ["tenant_id", "name"])
    # Stats aggregate calls per endpoint over a time window.
    op.create_index(
        "ix_usage_events_tenant_endpoint_ts",
        "usage_events",
        ["tenant_id", "endpoint", "ts"],
    )


def downgrade() -> None:
    op.drop_index("ix_usage_events_tenant_endpoint_ts", table_name="usage_events")
    op.drop_index("ix_entities_tenant_name", table_name="entities")
