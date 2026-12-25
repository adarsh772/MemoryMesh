"""Write-path worker: consume fact jobs, extract, then resolve contradictions.

Safety properties:
- shards are leased so one worker reads a shard at a time;
- a shard with parked retries is not read further, preserving entity order;
- processing is idempotent: a fact that is no longer ``pending`` is skipped;
- the classifier only sees ambiguous pairs, outside the resolution transaction;
- resolution runs under a per-entity advisory lock in one transaction.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.classifier import (
    Classifier,
    ClassifierVerdict,
    build_classifier,
    fact_pair_hash,
)
from app.agents.extractor import ExtractedFact, Extractor, SourceFact
from app.core.cache import invalidate_fact_cache
from app.core.candidates import Candidate, find_candidates
from app.core.config import Settings
from app.core.embedding import Embedder, EmbeddingError, build_embedder
from app.core.logging import request_id_var
from app.core.metrics import (
    QUEUE_DEAD_LETTERS,
    QUEUE_LAG,
    QUEUE_PENDING,
    QUEUE_RETRY_BACKLOG,
    record_worker_outcome,
)
from app.core.resolver import (
    AppliedDecision,
    acquire_entity_lock,
    apply_decision,
)
from app.core.rules import FactView, RuleDecision, RuleOutcome, best_candidate, evaluate
from app.core.tracing import set_span_error, span_from_carrier, tracer
from app.db.models import Entity, Fact, Source
from app.db.session import tenant_session
from app.queue.streams import FactQueue, ShardLeases

logger = logging.getLogger(__name__)

_REJECT_REASON = "extracted assertion did not match the submitted fact"


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _pass_through(source: SourceFact) -> ExtractedFact:
    """No untrusted text: nothing to extract, so no model call is made."""
    return ExtractedFact(
        entity=source.entity,
        attribute=source.attribute,
        value=source.value,
        context=source.context,
        observed_at=source.observed_at,
        confidence=source.confidence,
    )


def _view(candidate: Candidate, *, attribute: str | None = None) -> FactView:
    return FactView(
        id=candidate.fact_id,
        attribute=attribute or candidate.attribute,
        value=candidate.value,
        context=candidate.context,
        observed_at=candidate.observed_at,
        reliability=candidate.reliability,
        status=candidate.status,
    )


def _outcome_name(applied: AppliedDecision) -> str:
    if applied.action in {"accept", "replace", "coexist"}:
        return "activated"
    if applied.action == "reject":
        return "rejected"
    if applied.action == "merge":
        return "merged"
    if applied.action == "historical":
        return "historical"
    return "deferred"


@dataclass(frozen=True, slots=True)
class _Snapshot:
    entity_id: uuid.UUID
    entity_name: str
    attribute: str
    value: Any
    context: dict[str, Any]
    observed_at: datetime
    confidence: float
    raw_text: str | None
    reliability: float


@dataclass
class WorkerStats:
    processed: int = 0
    activated: int = 0
    rejected: int = 0
    merged: int = 0
    historical: int = 0
    deferred: int = 0
    skipped: int = 0
    retried: int = 0
    dead_lettered: int = 0


class FactWorker:
    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        queue: FactQueue,
        extractor: Extractor,
        embedder: Embedder | None = None,
        classifier: Classifier | None = None,
        consumer_name: str | None = None,
        shards: list[int] | None = None,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.queue = queue
        self.extractor = extractor
        self.embedder = embedder or build_embedder(settings)
        self.classifier = classifier or build_classifier(settings, queue.redis)
        self.consumer_name = consumer_name or f"worker-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.shards = (
            list(shards) if shards is not None else list(range(queue.shard_count))
        )
        self.leases = ShardLeases(
            queue.redis,
            queue.prefix,
            self.consumer_name,
            settings.queue_shard_lease_ms,
        )
        self.stats = WorkerStats()
        self._active: set[int] = set()
        self._last_recovery: dict[int, float] = {}
        self._last_metrics = 0.0

    async def aclose(self) -> None:
        for component in (self.embedder, self.classifier):
            closer = getattr(component, "aclose", None)
            if closer is not None:
                await closer()

    async def start(self) -> None:
        await self.queue.ensure_all_groups()
        for shard in self.shards:
            if await self.leases.acquire(shard):
                self._active.add(shard)
        logger.info("worker_started", extra={"event": "worker_started"})

    async def stop(self) -> None:
        for shard in list(self._active):
            await self.leases.release(shard)
        self._active.clear()
        logger.info("worker_stopped", extra={"event": "worker_stopped"})

    async def _refresh_leases(self) -> None:
        for shard in list(self.shards):
            if shard in self._active:
                if not await self.leases.renew(shard):
                    self._active.discard(shard)
            elif await self.leases.acquire(shard):
                self._active.add(shard)

    async def _refresh_metrics(self) -> None:
        if not self.settings.metrics_enabled:
            return
        now = time.monotonic()
        interval = max(0.1, self.settings.metrics_refresh_seconds)
        if now - self._last_metrics < interval:
            return
        self._last_metrics = now
        for shard in range(self.queue.shard_count):
            try:
                QUEUE_LAG.labels(shard=str(shard)).set(await self.queue.lag(shard))
                QUEUE_PENDING.labels(shard=str(shard)).set(
                    await self.queue.pending_count(shard)
                )
                QUEUE_RETRY_BACKLOG.labels(shard=str(shard)).set(
                    await self.queue.retry_backlog(shard)
                )
            except Exception as exc:
                logger.debug(
                    "queue_metrics_failed",
                    extra={
                        "event": "queue_metrics_failed",
                        "queue_shard": shard,
                        "error_type": type(exc).__name__,
                    },
                )
        try:
            QUEUE_DEAD_LETTERS.set(await self.queue.dead_letter_count())
        except Exception as exc:
            logger.debug(
                "dead_letter_metrics_failed",
                extra={"event": "dead_letter_metrics_failed", "error_type": type(exc).__name__},
            )

    async def process_once(self) -> int:
        await self._refresh_leases()
        await self._refresh_metrics()
        processed = 0
        for shard in sorted(self._active):
            # Renew just before use so a long cycle does not lose later shards.
            if not await self.leases.renew(shard):
                self._active.discard(shard)
                continue
            processed += await self._process_shard(shard)
        return processed

    async def run(self, stop_event: asyncio.Event | None = None) -> None:
        stop = stop_event or asyncio.Event()
        await self.start()
        try:
            while not stop.is_set():
                try:
                    processed = await self.process_once()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "worker_iteration_failed",
                        extra={
                            "event": "worker_iteration_failed",
                            "error_type": type(exc).__name__,
                        },
                    )
                    processed = 0
                if processed == 0:
                    try:
                        await asyncio.wait_for(
                            stop.wait(), timeout=self.settings.worker_poll_seconds
                        )
                    except TimeoutError:
                        pass
        finally:
            await self.stop()

    # --- shard processing ---------------------------------------------
    async def _process_shard(self, shard: int) -> int:
        processed = 0

        # Parked retries are earlier stream positions: finish them before newer
        # work for this entity so ordering survives failures.
        for retry in await self.queue.due_retries(shard):
            await self._handle_retry(shard, retry)
            processed += 1

        if await self.queue.retry_backlog(shard) > 0:
            # Preserve ordering: later facts wait for earlier retries.
            return processed

        if self._should_recover(shard):
            for message_id, fields in await self.queue.recover(shard, self.consumer_name):
                await self._handle_stream(shard, message_id, fields)
                processed += 1
                if await self.queue.retry_backlog(shard) > 0:
                    # A recovered fact failed; hold newer work for this entity.
                    return processed

        for message_id, fields in await self.queue.read(shard, self.consumer_name, count=1):
            await self._handle_stream(shard, message_id, fields)
            processed += 1

        return processed

    def _should_recover(self, shard: int) -> bool:
        now = time.monotonic()
        last = self._last_recovery.get(shard)
        interval = self.settings.queue_recover_interval_seconds
        if last is None or now - last >= interval:
            self._last_recovery[shard] = now
            return True
        return False

    # --- message handling ---------------------------------------------
    async def _handle_stream(
        self, shard: int, message_id: str, fields: dict[str, str]
    ) -> None:
        attempts = int(fields.get("attempts", "0"))
        request_id = fields.get("request_id") or f"stream:{message_id}"
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        outcome = "failed"
        carrier = {
            key: value
            for key, value in fields.items()
            if key in {"traceparent", "tracestate", "baggage"}
        }
        try:
            with span_from_carrier(
                carrier,
                "worker.process_fact",
                attributes={
                    "messaging.system": "redis",
                    "messaging.destination": self.queue.stream(shard),
                    "fact.id": str(fields.get("fact_id", "")),
                    "tenant.id": str(fields.get("tenant_id", "")),
                    "request.id": request_id,
                },
            ) as span:
                try:
                    outcome = await self._process(fields)
                except Exception as exc:
                    set_span_error(span, exc)
                    await self._fail(shard, fields, attempts, exc, from_retry=False)
                else:
                    self._count(outcome)
                finally:
                    record_worker_outcome(outcome, time.perf_counter() - started)
        finally:
            try:
                await self.queue.ack(shard, message_id)
            finally:
                request_id_var.reset(token)

    async def _handle_retry(self, shard: int, retry: dict[str, Any]) -> None:
        attempts = int(retry.get("attempts", "0"))
        request_id = str(retry.get("request_id") or f"retry:{retry.get('fact_id')}")
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        outcome = "failed"
        carrier = {
            key: str(value)
            for key, value in retry.items()
            if key in {"traceparent", "tracestate", "baggage"}
        }
        try:
            with span_from_carrier(
                carrier,
                "worker.process_fact",
                attributes={
                    "messaging.system": "redis",
                    "messaging.destination": self.queue.stream(shard),
                    "fact.id": str(retry.get("fact_id", "")),
                    "tenant.id": str(retry.get("tenant_id", "")),
                    "request.id": request_id,
                },
            ) as span:
                try:
                    outcome = await self._process(retry)
                except Exception as exc:
                    set_span_error(span, exc)
                    await self._fail(shard, retry, attempts, exc, from_retry=True)
                else:
                    self._count(outcome)
                    await self.queue.complete_retry(shard, str(retry["fact_id"]))
                finally:
                    record_worker_outcome(outcome, time.perf_counter() - started)
        finally:
            request_id_var.reset(token)

    async def _fail(
        self,
        shard: int,
        fields: dict[str, Any],
        attempts: int,
        exc: Exception,
        *,
        from_retry: bool,
    ) -> None:
        new_attempts = attempts + 1
        logger.warning(
            "fact_processing_failed",
            extra={
                "event": "fact_processing_failed",
                "fact_id": fields.get("fact_id"),
                "tenant_id": fields.get("tenant_id"),
                "error_type": type(exc).__name__,
            },
        )
        if new_attempts >= self.queue.retry_max_attempts:
            await self.queue.dead_letter(
                shard,
                tenant_id=str(fields.get("tenant_id")),
                entity_id=str(fields.get("entity_id")),
                fact_id=str(fields.get("fact_id")),
                attempts=new_attempts,
                error_type=type(exc).__name__,
                request_id=str(fields.get("request_id") or "") or None,
            )
            self.stats.dead_lettered += 1
            if from_retry:
                await self.queue.complete_retry(shard, str(fields["fact_id"]))
            return

        await self.queue.schedule_retry(
            shard,
            tenant_id=str(fields.get("tenant_id")),
            entity_id=str(fields.get("entity_id")),
            fact_id=str(fields.get("fact_id")),
            attempts=new_attempts,
            request_id=str(fields.get("request_id") or "") or None,
        )
        self.stats.retried += 1

    def _count(self, outcome: str) -> None:
        self.stats.processed += 1
        if outcome == "activated":
            self.stats.activated += 1
        elif outcome == "rejected":
            self.stats.rejected += 1
        elif outcome == "merged":
            self.stats.merged += 1
        elif outcome == "historical":
            self.stats.historical += 1
        elif outcome == "deferred":
            self.stats.deferred += 1
        else:
            self.stats.skipped += 1

    # --- core processing ----------------------------------------------
    async def _process(self, fields: dict[str, Any]) -> str:
        tenant_id = uuid.UUID(str(fields["tenant_id"]))
        fact_id = uuid.UUID(str(fields["fact_id"]))

        snapshot = await self._load_snapshot(tenant_id, fact_id)
        if snapshot is None:
            return "skipped"

        source = SourceFact(
            entity=snapshot.entity_name,
            attribute=snapshot.attribute,
            value=snapshot.value,
            context=snapshot.context,
            observed_at=snapshot.observed_at,
            confidence=snapshot.confidence,
            raw_text=snapshot.raw_text,
        )
        if source.raw_text and source.raw_text.strip():
            with tracer().start_as_current_span(
                "worker.extract",
                attributes={"extractor": self.extractor.name, "fact.id": str(fact_id)},
            ):
                extraction = await self.extractor.extract(source)
        else:
            extraction = _pass_through(source)
        mismatch = snapshot.raw_text is not None and not self._matches(source, extraction)

        embedding: list[float] | None = None
        verdict: ClassifierVerdict | None = None
        classified_pair_hash: str | None = None

        incoming_view = FactView(
            id=fact_id,
            attribute=snapshot.attribute,
            value=snapshot.value,
            context=snapshot.context,
            observed_at=snapshot.observed_at,
            reliability=snapshot.reliability,
        )

        if not mismatch:
            embedding = await self._embed_attribute(snapshot.attribute)
            exact, fuzzy = await self._find_candidates(
                tenant_id=tenant_id,
                snapshot=snapshot,
                fact_id=fact_id,
                embedding=embedding,
            )
            outcome = evaluate(
                incoming_view,
                [_view(item) for item in exact],
                [_view(item) for item in fuzzy],
                low_reliability_threshold=self.settings.low_reliability_threshold,
            )
            if outcome.decision is None and outcome.ambiguous_candidate_id is not None:
                candidate = next(
                    item
                    for item in exact
                    if item.fact_id == outcome.ambiguous_candidate_id
                )
                candidate_view = _view(candidate)
                classified_pair_hash = fact_pair_hash(
                    tenant_id, incoming_view, candidate_view
                )
                try:
                    with tracer().start_as_current_span(
                        "worker.classify",
                        attributes={"fact.id": str(fact_id)},
                    ):
                        verdict = await self.classifier.classify(
                            tenant_id=tenant_id,
                            incoming=incoming_view,
                            candidate=candidate_view,
                        )
                except Exception as exc:
                    logger.warning(
                        "classifier_failed",
                        extra={
                            "event": "classifier_failed",
                            "tenant_id": str(tenant_id),
                            "fact_id": str(fact_id),
                            "error_type": type(exc).__name__,
                        },
                    )
                    verdict = None

        with tracer().start_as_current_span(
            "worker.resolve",
            attributes={"fact.id": str(fact_id), "entity.id": str(snapshot.entity_id)},
        ):
            applied = await self._resolve(
                tenant_id=tenant_id,
                fact_id=fact_id,
                snapshot=snapshot,
                extraction=extraction,
                embedding=embedding,
                verdict=verdict,
                classified_pair_hash=classified_pair_hash,
                mismatch=mismatch,
            )
        if applied is None:
            return "skipped"

        try:
            await invalidate_fact_cache(
                self.queue.redis,
                tenant_id=tenant_id,
                entity_id=snapshot.entity_id,
            )
        except Exception as exc:
            logger.warning(
                "cache_invalidation_failed",
                extra={
                    "event": "cache_invalidation_failed",
                    "tenant_id": str(tenant_id),
                    "entity_id": str(snapshot.entity_id),
                    "error_type": type(exc).__name__,
                },
            )
        return _outcome_name(applied)

    async def _resolve(
        self,
        *,
        tenant_id: uuid.UUID,
        fact_id: uuid.UUID,
        snapshot: _Snapshot,
        extraction: ExtractedFact,
        embedding: list[float] | None,
        verdict: ClassifierVerdict | None,
        classified_pair_hash: str | None,
        mismatch: bool,
    ) -> AppliedDecision | None:
        async with tenant_session(
            self.session_factory, role=self.settings.db_app_role, tenant_id=tenant_id
        ) as session:
            await acquire_entity_lock(
                session,
                tenant_id=tenant_id,
                entity_id=snapshot.entity_id,
                attribute=snapshot.attribute,
            )
            fact = await session.get(Fact, fact_id, with_for_update=True)
            if fact is None or fact.status != "pending":
                return None

            if embedding is not None and fact.attribute_embedding is None:
                fact.attribute_embedding = embedding

            if mismatch:
                decision: RuleDecision | None = RuleDecision(
                    action="reject",
                    reason=_REJECT_REASON,
                    method=self.extractor.method,
                    model=self.extractor.model,
                )
            else:
                exact, fuzzy = await find_candidates(
                    session,
                    tenant_id=tenant_id,
                    entity_id=snapshot.entity_id,
                    attribute=snapshot.attribute,
                    exclude_fact_id=fact_id,
                    incoming_embedding=embedding,
                    similarity_threshold=self.settings.fuzzy_attribute_threshold,
                    fuzzy_limit=self.settings.fuzzy_candidate_limit,
                    default_reliability=self.settings.default_source_reliability,
                )
                incoming_view = FactView(
                    id=fact_id,
                    attribute=snapshot.attribute,
                    value=snapshot.value,
                    context=snapshot.context,
                    observed_at=snapshot.observed_at,
                    reliability=snapshot.reliability,
                )
                outcome: RuleOutcome = evaluate(
                    incoming_view,
                    [_view(item) for item in exact],
                    [_view(item) for item in fuzzy],
                    low_reliability_threshold=self.settings.low_reliability_threshold,
                )
                decision = outcome.decision
                if decision is None:
                    decision = self._fallback_decision(
                        tenant_id=tenant_id,
                        incoming=incoming_view,
                        exact=exact,
                        outcome=outcome,
                        verdict=verdict,
                        classified_pair_hash=classified_pair_hash,
                    )

            assert decision is not None
            return await apply_decision(
                session,
                fact=fact,
                decision=decision,
                settings=self.settings,
                extractor_method=self.extractor.method,
                extractor_confidence=extraction.confidence,
            )

    def _fallback_decision(
        self,
        *,
        tenant_id: uuid.UUID,
        incoming: FactView,
        exact: list[Candidate],
        outcome: RuleOutcome,
        verdict: ClassifierVerdict | None,
        classified_pair_hash: str | None,
    ) -> RuleDecision:
        candidate = best_candidate(incoming, [_view(item) for item in exact])
        candidate_id = candidate.id if candidate is not None else None
        if candidate is not None and classified_pair_hash is not None:
            fresh_hash = fact_pair_hash(tenant_id, incoming, candidate)
            if fresh_hash == classified_pair_hash and verdict is not None:
                if verdict.confidence < self.settings.classifier_min_confidence:
                    return RuleDecision(
                        action="defer",
                        reason=(
                            f"classifier confidence {verdict.confidence:.2f} below "
                            f"threshold {self.settings.classifier_min_confidence:.2f}; "
                            "review required"
                        ),
                        candidate_id=candidate_id,
                        method="llm",
                        model=verdict.model,
                    )
                return RuleDecision(
                    action=verdict.action,
                    reason=(
                        f"classifier: {verdict.reason} "
                        f"(confidence {verdict.confidence:.2f})"
                    ),
                    candidate_id=candidate_id,
                    method="llm",
                    model=verdict.model,
                )
        if verdict is None:
            suffix = "classifier unavailable or produced an unusable result; review required"
        else:
            suffix = "state changed since classification; review required"
        return RuleDecision(
            action="defer",
            reason=f"{outcome.ambiguity_reason}; {suffix}",
            candidate_id=candidate_id,
            method="rule",
        )

    async def _load_snapshot(
        self, tenant_id: uuid.UUID, fact_id: uuid.UUID
    ) -> _Snapshot | None:
        async with tenant_session(
            self.session_factory, role=self.settings.db_app_role, tenant_id=tenant_id
        ) as session:
            fact = await session.get(Fact, fact_id)
            if fact is None or fact.status != "pending":
                return None
            entity = await session.get(Entity, fact.entity_id)
            if entity is None:
                raise ValueError("entity not found for fact")
            reliability = self.settings.default_source_reliability
            if fact.source_id is not None:
                value = await session.scalar(
                    select(Source.reliability).where(
                        Source.tenant_id == tenant_id,
                        Source.id == fact.source_id,
                    )
                )
                if value is not None:
                    reliability = float(value)
            return _Snapshot(
                entity_id=fact.entity_id,
                entity_name=entity.name,
                attribute=fact.attribute,
                value=fact.value,
                context=fact.context,
                observed_at=fact.valid_from,
                confidence=float(fact.confidence),
                raw_text=fact.raw_text,
                reliability=reliability,
            )

    async def _find_candidates(
        self,
        *,
        tenant_id: uuid.UUID,
        snapshot: _Snapshot,
        fact_id: uuid.UUID,
        embedding: list[float] | None,
    ) -> tuple[list[Candidate], list[Candidate]]:
        async with tenant_session(
            self.session_factory, role=self.settings.db_app_role, tenant_id=tenant_id
        ) as session:
            return await find_candidates(
                session,
                tenant_id=tenant_id,
                entity_id=snapshot.entity_id,
                attribute=snapshot.attribute,
                exclude_fact_id=fact_id,
                incoming_embedding=embedding,
                similarity_threshold=self.settings.fuzzy_attribute_threshold,
                fuzzy_limit=self.settings.fuzzy_candidate_limit,
                default_reliability=self.settings.default_source_reliability,
            )

    async def _embed_attribute(self, attribute: str) -> list[float] | None:
        try:
            return await self.embedder.embed(attribute)
        except EmbeddingError as exc:
            logger.warning(
                "attribute_embedding_failed",
                extra={
                    "event": "attribute_embedding_failed",
                    "error_type": type(exc).__name__,
                },
            )
            return None
        except Exception as exc:
            logger.warning(
                "attribute_embedding_failed",
                extra={
                    "event": "attribute_embedding_failed",
                    "error_type": type(exc).__name__,
                },
            )
            return None

    @staticmethod
    def _matches(source: SourceFact, extraction: ExtractedFact) -> bool:
        return (
            extraction.entity == source.entity
            and extraction.attribute == source.attribute
            and _canonical(extraction.value) == _canonical(source.value)
        )
