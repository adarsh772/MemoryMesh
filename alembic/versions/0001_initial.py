"""Initial schema: tables, indexes, RLS, append-only guards.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-11
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "memorymesh_app"

_TENANT_TABLES = (
    "sources",
    "entities",
    "facts",
    "relations",
    "decisions",
    "api_keys",
    "usage_events",
)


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
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # Least-privilege application role. The connecting role must be a member
    # (a superuser in local/development) and every request transaction runs
    # SET LOCAL ROLE memorymesh_app before touching tenant data.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                CREATE ROLE {APP_ROLE} NOLOGIN;
            END IF;
        END
        $$
        """
    )

    op.create_table(
        "sources",
        _uuid_pk(),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column(
            "reliability",
            sa.Numeric(4, 3),
            nullable=False,
            server_default=sa.text("0.500"),
        ),
        _created_at(),
        sa.UniqueConstraint("tenant_id", "name", name="uq_sources_tenant_name"),
        sa.CheckConstraint(
            "reliability >= 0 AND reliability <= 1", name="ck_sources_reliability_range"
        ),
    )
    op.create_index("ix_sources_tenant_id", "sources", ["tenant_id"])

    op.create_table(
        "entities",
        _uuid_pk(),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("external_ref", sa.Text(), nullable=True),
        _created_at(),
        sa.UniqueConstraint("tenant_id", "type", "name", name="uq_entities_tenant_type_name"),
    )
    op.create_index("ix_entities_tenant_id", "entities", ["tenant_id"])

    op.create_table(
        "facts",
        _uuid_pk(),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column("attribute", sa.Text(), nullable=False),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        sa.Column(
            "context",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "valid_from",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "confidence",
            sa.Numeric(4, 3),
            nullable=False,
            server_default=sa.text("1.000"),
        ),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("source_id", sa.Uuid(), nullable=True),
        sa.Column("asserted_by", sa.Text(), nullable=True),
        sa.Column("embedding", Vector(1536), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        _created_at(),
        sa.ForeignKeyConstraint(
            ["entity_id"],
            ["entities.id"],
            name="fk_facts_entity_id_entities",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["sources.id"],
            name="fk_facts_source_id_sources",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_facts_tenant_idempotency"),
        sa.CheckConstraint(
            "status IN ('pending','active','historical','rejected','disputed')",
            name="ck_facts_status_valid",
        ),
    )
    op.create_index(
        "ix_facts_tenant_entity_attribute_window",
        "facts",
        ["tenant_id", "entity_id", "attribute", "valid_from", "valid_to"],
    )
    op.create_index(
        "ix_facts_current",
        "facts",
        ["tenant_id", "entity_id", "attribute"],
        postgresql_where=sa.text("valid_to IS NULL"),
    )
    op.execute(
        "CREATE INDEX ix_facts_embedding_hnsw ON facts "
        "USING hnsw (embedding vector_cosine_ops)"
    )

    op.create_table(
        "relations",
        _uuid_pk(),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("from_fact_id", sa.Uuid(), nullable=False),
        sa.Column("to_fact_id", sa.Uuid(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        _created_at(),
        sa.ForeignKeyConstraint(
            ["from_fact_id"],
            ["facts.id"],
            name="fk_relations_from_fact_id_facts",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["to_fact_id"],
            ["facts.id"],
            name="fk_relations_to_fact_id_facts",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "tenant_id", "from_fact_id", "to_fact_id", "type", name="uq_relations_edge"
        ),
        sa.CheckConstraint(
            "type IN ('supersedes','contradicts','depends_on','derived_from')",
            name="ck_relations_relation_type_valid",
        ),
    )
    op.create_index(
        "ix_relations_tenant_from_fact", "relations", ["tenant_id", "from_fact_id"]
    )
    op.create_index("ix_relations_tenant_to_fact", "relations", ["tenant_id", "to_fact_id"])

    op.create_table(
        "decisions",
        _uuid_pk(),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("fact_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("method", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=True),
        _created_at(),
        sa.ForeignKeyConstraint(
            ["fact_id"], ["facts.id"], name="fk_decisions_fact_id_facts", ondelete="RESTRICT"
        ),
        sa.CheckConstraint(
            "action IN ('replace','modify','coexist','reject')",
            name="ck_decisions_decision_action_valid",
        ),
        sa.CheckConstraint(
            "method IN ('rule','llm','human')", name="ck_decisions_decision_method_valid"
        ),
    )
    op.create_index("ix_decisions_tenant_fact", "decisions", ["tenant_id", "fact_id"])

    op.create_table(
        "api_keys",
        _uuid_pk(),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("key_prefix", sa.Text(), nullable=False),
        sa.Column("key_hash", sa.Text(), nullable=False),
        sa.Column(
            "scopes",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{read}'::text[]"),
        ),
        _created_at(),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("key_hash", name="uq_api_keys_key_hash"),
        sa.CheckConstraint(
            "cardinality(scopes) > 0 AND scopes <@ ARRAY['read','write','admin']::text[]",
            name="ck_api_keys_scopes_valid",
        ),
    )
    op.create_index("ix_api_keys_tenant_id", "api_keys", ["tenant_id"])
    op.create_index("ix_api_keys_key_prefix", "api_keys", ["key_prefix"])

    op.create_table(
        "usage_events",
        _uuid_pk(),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("api_key_id", sa.Uuid(), nullable=True),
        sa.Column("endpoint", sa.Text(), nullable=False),
        sa.Column(
            "ts",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["api_key_id"],
            ["api_keys.id"],
            name="fk_usage_events_api_key_id_api_keys",
            ondelete="SET NULL",
        ),
    )
    op.create_index("ix_usage_events_tenant_ts", "usage_events", ["tenant_id", "ts"])

    # --- Grants to the least-privilege app role -------------------------
    op.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    op.execute(
        f"GRANT SELECT, INSERT ON sources, entities, api_keys, usage_events TO {APP_ROLE}"
    )
    op.execute(f"GRANT UPDATE ON sources, entities, api_keys TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON facts TO {APP_ROLE}")
    # Column-level UPDATE: the value (and every other immutable column) is not
    # writable even if the trigger below were disabled.
    op.execute(
        f"GRANT UPDATE (valid_to, status, confidence, version) ON facts TO {APP_ROLE}"
    )
    op.execute(f"GRANT SELECT, INSERT ON relations, decisions TO {APP_ROLE}")

    # --- Tenant context + RLS -------------------------------------------
    op.execute(
        """
        CREATE FUNCTION current_tenant_id() RETURNS uuid
        LANGUAGE sql STABLE AS $$
            SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid
        $$
        """
    )

    for table in _TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")

    for table in _TENANT_TABLES:
        if table == "api_keys":
            # Auth bootstrap: a row is visible only when it is the presented
            # key (its exact hash was set for this transaction) or belongs to
            # the already-established tenant.
            op.execute(
                f"""
                CREATE POLICY {table}_tenant_isolation ON {table}
                USING (
                    tenant_id = current_tenant_id()
                    OR key_hash = NULLIF(current_setting('app.key_hash', true), '')
                )
                WITH CHECK (tenant_id = current_tenant_id())
                """
            )
        else:
            op.execute(
                f"""
                CREATE POLICY {table}_tenant_isolation ON {table}
                USING (tenant_id = current_tenant_id())
                WITH CHECK (tenant_id = current_tenant_id())
                """
            )

    # --- Append-only guards ---------------------------------------------
    op.execute(
        """
        CREATE FUNCTION facts_forbid_immutable_update() RETURNS trigger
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
    op.execute(
        """
        CREATE FUNCTION forbid_row_delete() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only: rows cannot be deleted', TG_TABLE_NAME
                USING ERRCODE = 'check_violation';
        END
        $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION forbid_row_update() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only: rows cannot be updated', TG_TABLE_NAME
                USING ERRCODE = 'check_violation';
        END
        $$
        """
    )

    op.execute(
        "CREATE TRIGGER trg_facts_immutable_update BEFORE UPDATE ON facts "
        "FOR EACH ROW EXECUTE FUNCTION facts_forbid_immutable_update()"
    )
    op.execute(
        "CREATE TRIGGER trg_facts_no_delete BEFORE DELETE ON facts "
        "FOR EACH ROW EXECUTE FUNCTION forbid_row_delete()"
    )
    for table in ("relations", "decisions"):
        op.execute(
            f"CREATE TRIGGER trg_{table}_no_update BEFORE UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_row_update()"
        )
        op.execute(
            f"CREATE TRIGGER trg_{table}_no_delete BEFORE DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_row_delete()"
        )


def downgrade() -> None:
    for table in (
        "usage_events",
        "decisions",
        "relations",
        "facts",
        "api_keys",
        "entities",
        "sources",
    ):
        op.drop_table(table)

    op.execute("DROP FUNCTION IF EXISTS forbid_row_update()")
    op.execute("DROP FUNCTION IF EXISTS forbid_row_delete()")
    op.execute("DROP FUNCTION IF EXISTS facts_forbid_immutable_update()")
    op.execute("DROP FUNCTION IF EXISTS current_tenant_id()")
    # The vector extension and the app role are cluster-level shared objects;
    # they are intentionally left in place.
