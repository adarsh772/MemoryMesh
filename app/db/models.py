"""SQLAlchemy models mirroring docs/4. DATABASE.md.

Invariants encoded here and enforced again in the database:
- tenant_id on every tenant table (RLS in the migration);
- facts are append-only (value never updated; close valid_to, insert a new row);
- every fact write carries an idempotency key unique per tenant;
- decisions (the audit log) are append-only and always carry a reason.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

FACT_STATUSES = ("pending", "active", "historical", "rejected", "disputed")
DECISION_ACTIONS = (
    "replace",
    "modify",
    "coexist",
    "reject",
    "merge",
    "historical",
    "defer",
    "accept",
)
RELATION_TYPES = ("supersedes", "contradicts", "depends_on", "derived_from")
DECISION_METHODS = ("rule", "llm", "human")
PROVENANCE_METHODS = ("rule", "llm", "human")
CONFLICT_STATUSES = ("open", "resolved")
HUMAN_CONFLICT_ACTIONS = ("replace", "coexist", "reject")
SCOPES = ("read", "write", "admin")
EMBEDDING_DIMENSIONS = 1536


def _pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        Uuid,
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Source(Base):
    __tablename__ = "sources"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_sources_tenant_name"),
        CheckConstraint("reliability >= 0 AND reliability <= 1", name="reliability_range"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    reliability: Mapped[Decimal] = mapped_column(
        Numeric(4, 3), nullable=False, server_default=text("0.500")
    )
    created_at: Mapped[datetime] = _created_at()


class Entity(Base):
    __tablename__ = "entities"
    __table_args__ = (
        UniqueConstraint("tenant_id", "type", "name", name="uq_entities_tenant_type_name"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    external_ref: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class Fact(Base):
    __tablename__ = "facts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_facts_tenant_idempotency"),
        Index(
            "ix_facts_tenant_entity_attribute_window",
            "tenant_id",
            "entity_id",
            "attribute",
            "valid_from",
            "valid_to",
        ),
        Index(
            "ix_facts_current",
            "tenant_id",
            "entity_id",
            "attribute",
            postgresql_where=text("valid_to IS NULL"),
        ),
        Index(
            "ix_facts_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        CheckConstraint(
            "status IN ('pending','active','historical','rejected','disputed')",
            name="status_valid",
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("entities.id", ondelete="RESTRICT"), nullable=False
    )
    attribute: Mapped[str] = mapped_column(Text, nullable=False)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    context: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    valid_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confidence: Mapped[Decimal] = mapped_column(
        Numeric(4, 3), nullable=False, server_default=text("1.000")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'pending'")
    )
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("sources.id", ondelete="RESTRICT")
    )
    asserted_by: Mapped[str | None] = mapped_column(Text)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    # Derived from the attribute name; used only for fuzzy candidate lookup.
    attribute_embedding: Mapped[list[float] | None] = mapped_column(
        Vector(EMBEDDING_DIMENSIONS)
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    # Untrusted raw input used by the extractor; never logged.
    raw_text: Mapped[str | None] = mapped_column(Text)
    request_hash: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()

    def __repr__(self) -> str:  # never include value contents in logs
        return f"Fact(id={self.id!r}, tenant_id={self.tenant_id!r}, status={self.status!r})"


class Relation(Base):
    __tablename__ = "relations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "from_fact_id", "to_fact_id", "type", name="uq_relations_edge"
        ),
        CheckConstraint(
            "type IN ('supersedes','contradicts','depends_on','derived_from')",
            name="relation_type_valid",
        ),
        Index("ix_relations_tenant_from_fact", "tenant_id", "from_fact_id"),
        Index("ix_relations_tenant_to_fact", "tenant_id", "to_fact_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    from_fact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("facts.id", ondelete="RESTRICT"), nullable=False
    )
    to_fact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("facts.id", ondelete="RESTRICT"), nullable=False
    )
    type: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _created_at()


class Decision(Base):
    __tablename__ = "decisions"
    __table_args__ = (
        CheckConstraint(
            "action IN ('replace','modify','coexist','reject','merge','historical',"
            "'defer','accept')",
            name="ck_decisions_decision_action_valid",
        ),
        CheckConstraint("method IN ('rule','llm','human')", name="decision_method_valid"),
        Index("ix_decisions_tenant_fact", "tenant_id", "fact_id"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    fact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("facts.id", ondelete="RESTRICT"), nullable=False
    )
    action: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    method: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class ApiKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (
        UniqueConstraint("key_hash", name="uq_api_keys_key_hash"),
        CheckConstraint(
            "cardinality(scopes) > 0 AND scopes <@ ARRAY['read','write','admin']::text[]",
            name="scopes_valid",
        ),
        Index("ix_api_keys_key_prefix", "key_prefix"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    key_prefix: Mapped[str] = mapped_column(Text, nullable=False)
    key_hash: Mapped[str] = mapped_column(Text, nullable=False)
    scopes: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{read}'::text[]")
    )
    created_at: Mapped[datetime] = _created_at()
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UsageEvent(Base):
    __tablename__ = "usage_events"
    __table_args__ = (Index("ix_usage_events_tenant_ts", "tenant_id", "ts"),)

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    api_key_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("api_keys.id", ondelete="SET NULL")
    )
    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class FactProvenance(Base):
    """One corroborating assertion recorded against a fact.

    The fact's own assertion is the first provenance row. Duplicates merged
    into a surviving fact append rows whose ``contributing_fact_id`` points at
    the subsumed fact, which makes corroboration explainable.
    """

    __tablename__ = "fact_provenance"
    __table_args__ = (
        CheckConstraint(
            "method IN ('rule','llm','human')", name="ck_fact_provenance_method_valid"
        ),
        Index("ix_fact_provenance_tenant_fact", "tenant_id", "fact_id"),
        Index(
            "ix_fact_provenance_tenant_contributing",
            "tenant_id",
            "contributing_fact_id",
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    fact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("facts.id", ondelete="RESTRICT"), nullable=False
    )
    contributing_fact_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("facts.id", ondelete="RESTRICT")
    )
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("sources.id", ondelete="RESTRICT")
    )
    asserted_by: Mapped[str | None] = mapped_column(Text)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    method: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[Decimal] = mapped_column(
        Numeric(4, 3), nullable=False, server_default=text("0.500")
    )
    created_at: Mapped[datetime] = _created_at()


class Conflict(Base):
    """A fact the engine could not resolve deterministically or by classifier."""

    __tablename__ = "conflicts"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "incoming_fact_id", name="uq_conflicts_tenant_incoming_fact"
        ),
        CheckConstraint(
            "status IN ('open','resolved')", name="ck_conflicts_status_valid"
        ),
        CheckConstraint(
            "method IN ('rule','llm','human')", name="ck_conflicts_method_valid"
        ),
        CheckConstraint(
            "resolution IS NULL OR resolution IN ('replace','coexist','reject')",
            name="ck_conflicts_resolution_valid",
        ),
        Index("ix_conflicts_tenant_status_created", "tenant_id", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = _pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("entities.id", ondelete="RESTRICT"), nullable=False
    )
    attribute: Mapped[str] = mapped_column(Text, nullable=False)
    incoming_fact_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("facts.id", ondelete="RESTRICT"), nullable=False
    )
    existing_fact_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("facts.id", ondelete="RESTRICT")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'open'")
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    method: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'rule'"))
    model: Mapped[str | None] = mapped_column(Text)
    resolution: Mapped[str | None] = mapped_column(Text)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    created_at: Mapped[datetime] = _created_at()
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
