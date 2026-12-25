"""Contradiction engine: provenance, conflicts, fuzzy attribute vectors.

Revision ID: 0003_contradiction_engine
Revises: 0002_write_path
Create Date: 2026-12-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "0003_contradiction_engine"
down_revision: str | None = "0002_write_path"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "memorymesh_app"

_NEW_TENANT_TABLES = ("fact_provenance", "conflicts")


def _uuid_pk() -> sa.Column[sa.Uuid]:
    return sa.Column(
        "id",
        sa.Uuid(),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )


def _created_at() -> sa.Column[sa.DateTime]:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )


def upgrade() -> None:
    # Derived, non-assertion metadata: safe for the app role to fill in later.
    op.add_column(
        "facts", sa.Column("attribute_embedding", Vector(1536), nullable=True)
    )
    op.execute(
        "CREATE INDEX ix_facts_attribute_embedding_hnsw ON facts "
        "USING hnsw (attribute_embedding vector_cosine_ops)"
    )

    # New dispositions are auditable, not inferred from reason strings.
    op.drop_constraint(
        "ck_decisions_decision_action_valid", "decisions", type_="check"
    )
    op.create_check_constraint(
        "ck_decisions_decision_action_valid",
        "decisions",
        "action IN ('replace','modify','coexist','reject','merge','historical',"
        "'defer','accept')",
    )

    op.create_table(
        "fact_provenance",
        _uuid_pk(),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("fact_id", sa.Uuid(), nullable=False),
        sa.Column("contributing_fact_id", sa.Uuid(), nullable=True),
        sa.Column("source_id", sa.Uuid(), nullable=True),
        sa.Column("asserted_by", sa.Text(), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("method", sa.Text(), nullable=False),
        sa.Column(
            "confidence",
            sa.Numeric(4, 3),
            nullable=False,
            server_default=sa.text("0.500"),
        ),
        _created_at(),
        sa.ForeignKeyConstraint(
            ["fact_id"],
            ["facts.id"],
            name="fk_fact_provenance_fact_id_facts",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["contributing_fact_id"],
            ["facts.id"],
            name="fk_fact_provenance_contributing_fact_id_facts",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["sources.id"],
            name="fk_fact_provenance_source_id_sources",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "method IN ('rule','llm','human')",
            name="ck_fact_provenance_method_valid",
        ),
    )
    op.create_index(
        "ix_fact_provenance_tenant_fact", "fact_provenance", ["tenant_id", "fact_id"]
    )
    op.create_index(
        "ix_fact_provenance_tenant_contributing",
        "fact_provenance",
        ["tenant_id", "contributing_fact_id"],
    )

    op.create_table(
        "conflicts",
        _uuid_pk(),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column("attribute", sa.Text(), nullable=False),
        sa.Column("incoming_fact_id", sa.Uuid(), nullable=False),
        sa.Column("existing_fact_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'open'")),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("method", sa.Text(), nullable=False, server_default=sa.text("'rule'")),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("resolution", sa.Text(), nullable=True),
        sa.Column("resolved_by", sa.Uuid(), nullable=True),
        _created_at(),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["entity_id"],
            ["entities.id"],
            name="fk_conflicts_entity_id_entities",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["incoming_fact_id"],
            ["facts.id"],
            name="fk_conflicts_incoming_fact_id_facts",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["existing_fact_id"],
            ["facts.id"],
            name="fk_conflicts_existing_fact_id_facts",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "tenant_id", "incoming_fact_id", name="uq_conflicts_tenant_incoming_fact"
        ),
        sa.CheckConstraint(
            "status IN ('open','resolved')", name="ck_conflicts_status_valid"
        ),
        sa.CheckConstraint(
            "method IN ('rule','llm','human')", name="ck_conflicts_method_valid"
        ),
        sa.CheckConstraint(
            "resolution IS NULL OR resolution IN ('replace','coexist','reject')",
            name="ck_conflicts_resolution_valid",
        ),
    )
    op.create_index(
        "ix_conflicts_tenant_status_created",
        "conflicts",
        ["tenant_id", "status", "created_at"],
    )

    # --- Grants ----------------------------------------------------------
    op.execute(f"GRANT SELECT, INSERT ON fact_provenance TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON conflicts TO {APP_ROLE}")
    # Only the review fields are writable; tenant identity and fact links are
    # fixed at creation.
    op.execute(
        "GRANT UPDATE (status, resolution, reason, method, model, resolved_by, "
        f"resolved_at) ON conflicts TO {APP_ROLE}"
    )
    # attribute_embedding is derived metadata, not part of the assertion. The
    # remaining fact columns stay unwritable through the column-level grant.
    op.execute(f"GRANT UPDATE (attribute_embedding) ON facts TO {APP_ROLE}")

    # --- RLS -------------------------------------------------------------
    for table in _NEW_TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY {table}_tenant_isolation ON {table}
            USING (tenant_id = current_tenant_id())
            WITH CHECK (tenant_id = current_tenant_id())
            """
        )

    # Provenance is append-only like decisions and relations.
    op.execute(
        "CREATE TRIGGER trg_fact_provenance_no_update BEFORE UPDATE ON fact_provenance "
        "FOR EACH ROW EXECUTE FUNCTION forbid_row_update()"
    )
    op.execute(
        "CREATE TRIGGER trg_fact_provenance_no_delete BEFORE DELETE ON fact_provenance "
        "FOR EACH ROW EXECUTE FUNCTION forbid_row_delete()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_fact_provenance_no_delete ON fact_provenance")
    op.execute("DROP TRIGGER IF EXISTS trg_fact_provenance_no_update ON fact_provenance")
    op.drop_table("conflicts")
    op.drop_table("fact_provenance")

    op.drop_index("ix_facts_attribute_embedding_hnsw", table_name="facts")
    op.drop_column("facts", "attribute_embedding")

    op.drop_constraint(
        "ck_decisions_decision_action_valid", "decisions", type_="check"
    )
    # NOT VALID keeps a downgrade possible when rows already use the new
    # dispositions; it still constrains new rows.
    op.execute(
        "ALTER TABLE decisions ADD CONSTRAINT ck_decisions_decision_action_valid "
        "CHECK (action IN ('replace','modify','coexist','reject')) NOT VALID"
    )
