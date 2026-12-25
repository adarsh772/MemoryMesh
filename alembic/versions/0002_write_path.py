"""Write path columns and append-only guard update.

Revision ID: 0002_write_path
Revises: 0001_initial
Create Date: 2026-12-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_write_path"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("facts", sa.Column("raw_text", sa.Text(), nullable=True))
    op.add_column("facts", sa.Column("request_hash", sa.Text(), nullable=True))

    # raw_text/request_hash are part of the submitted assertion and must never
    # be rewritten in place (append-only facts).
    op.execute(
        """
        CREATE OR REPLACE FUNCTION facts_forbid_immutable_update() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
               OR NEW.entity_id IS DISTINCT FROM OLD.entity_id
               OR NEW.attribute IS DISTINCT FROM OLD.attribute
               OR NEW.value IS DISTINCT FROM OLD.value
               OR NEW.context IS DISTINCT FROM OLD.context
               OR NEW.valid_from IS DISTINCT FROM OLD.valid_from
               OR NEW.source_id IS DISTINCT FROM OLD.source_id
               OR NEW.asserted_by IS DISTINCT FROM OLD.asserted_by
               OR NEW.embedding IS DISTINCT FROM OLD.embedding
               OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
               OR NEW.raw_text IS DISTINCT FROM OLD.raw_text
               OR NEW.request_hash IS DISTINCT FROM OLD.request_hash
               OR NEW.created_at IS DISTINCT FROM OLD.created_at
            THEN
                RAISE EXCEPTION
                    'facts is append-only: immutable column changed on fact %', OLD.id
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )


def downgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION facts_forbid_immutable_update() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id
               OR NEW.entity_id IS DISTINCT FROM OLD.entity_id
               OR NEW.attribute IS DISTINCT FROM OLD.attribute
               OR NEW.value IS DISTINCT FROM OLD.value
               OR NEW.context IS DISTINCT FROM OLD.context
               OR NEW.valid_from IS DISTINCT FROM OLD.valid_from
               OR NEW.source_id IS DISTINCT FROM OLD.source_id
               OR NEW.asserted_by IS DISTINCT FROM OLD.asserted_by
               OR NEW.embedding IS DISTINCT FROM OLD.embedding
               OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
               OR NEW.created_at IS DISTINCT FROM OLD.created_at
            THEN
                RAISE EXCEPTION
                    'facts is append-only: immutable column changed on fact %', OLD.id
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.drop_column("facts", "request_hash")
    op.drop_column("facts", "raw_text")
