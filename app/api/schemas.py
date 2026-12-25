"""Request/response schemas for the public API."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class FactCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity: str = Field(min_length=1, max_length=512)
    entity_type: str = Field(default="generic", min_length=1, max_length=128)
    attribute: str = Field(min_length=1, max_length=256)
    value: Any
    context: dict[str, Any] = Field(default_factory=dict)
    source: str | None = Field(default=None, max_length=512)
    asserted_by: str | None = Field(default=None, max_length=256)
    observed_at: datetime | None = None
    # Untrusted text handed to the extractor; never logged.
    raw_text: str | None = Field(default=None, max_length=65536)
    idempotency_key: str | None = Field(default=None, max_length=200)

    @field_validator("entity", "attribute", "entity_type")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped

    @field_validator("observed_at")
    @classmethod
    def _as_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class FactAccepted(BaseModel):
    fact_id: uuid.UUID
    status: str
    idempotent_replay: bool


class FactSummary(BaseModel):
    id: uuid.UUID
    entity_id: uuid.UUID
    attribute: str
    value: Any
    context: dict[str, Any]
    status: str
    confidence: float
    observed_at: datetime
    valid_to: datetime | None
    source_id: uuid.UUID | None
    asserted_by: str | None


class ConflictRead(BaseModel):
    id: uuid.UUID
    entity_id: uuid.UUID
    entity: str | None
    attribute: str
    status: str
    reason: str
    method: str
    model: str | None
    resolution: str | None
    created_at: datetime
    resolved_at: datetime | None
    incoming: FactSummary
    existing: FactSummary | None


class ConflictList(BaseModel):
    items: list[ConflictRead]
    total: int
    limit: int
    offset: int


class ConflictResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["replace", "coexist", "reject"]
    reason: str = Field(min_length=1, max_length=2000)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class ConflictResolved(BaseModel):
    conflict_id: uuid.UUID
    status: str
    resolution: str
    resolved_at: datetime


class EntityRead(BaseModel):
    id: uuid.UUID
    type: str
    name: str
    external_ref: str | None
    created_at: datetime


class QueryResult(BaseModel):
    entity: EntityRead
    attribute: str | None
    as_of: datetime
    context: dict[str, Any] | None
    facts: list[FactSummary]
    cached: bool


class DecisionRead(BaseModel):
    id: uuid.UUID
    action: str
    reason: str
    method: str
    model: str | None
    created_at: datetime


class RelationRead(BaseModel):
    direction: Literal["outgoing", "incoming"]
    type: str
    other_fact_id: uuid.UUID
    created_at: datetime


class HistoryFact(FactSummary):
    decisions: list[DecisionRead] = Field(default_factory=list)
    relations: list[RelationRead] = Field(default_factory=list)


class EntityHistory(BaseModel):
    entity: EntityRead
    facts: list[HistoryFact]
    total: int


class ProvenanceRead(BaseModel):
    id: uuid.UUID
    fact_id: uuid.UUID
    contributing_fact_id: uuid.UUID | None
    source_id: uuid.UUID | None
    asserted_by: str | None
    observed_at: datetime
    method: str
    confidence: float
    created_at: datetime


class SourceRead(BaseModel):
    id: uuid.UUID
    name: str
    type: str
    reliability: float


class ConfidenceBreakdown(BaseModel):
    stored: float
    computed: float
    source_reliability: float
    recency: float
    corroboration: float
    corroborations: int
    weights: dict[str, float]


class FactExplanation(BaseModel):
    fact: FactSummary
    entity: EntityRead
    decisions: list[DecisionRead]
    provenance: list[ProvenanceRead]
    relations: list[RelationRead]
    source: SourceRead | None
    confidence: ConfidenceBreakdown


class StatsResponse(BaseModel):
    tenant_id: uuid.UUID
    days: int
    since: datetime
    until: datetime
    dau: int
    active_api_keys: int
    facts_added: int
    queries: int
    conflicts_resolved: int
    total_requests: int
