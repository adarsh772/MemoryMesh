"""Sharded Redis Streams queue with per-entity ordering, retries, and a DLQ.

Messages are sharded by ``entity_id``. A shard is consumed by one worker at a
time (lease), so messages for the same entity are processed in stream order.

Retries are parked in a per-shard sorted set with exponential backoff. While a
shard has parked retries, the worker does not read new messages for that shard,
so a retried fact is applied before later facts for the same entity.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from typing import Any, cast

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from app.core.config import Settings
from app.core.logging import request_id_var
from app.core.tracing import inject_trace_context

logger = logging.getLogger(__name__)


class FactQueue:
    def __init__(self, redis: Redis, settings: Settings) -> None:
        self.redis = redis
        self.prefix = settings.queue_stream_prefix
        self.group = settings.queue_group
        self.shard_count = max(1, settings.queue_shard_count)
        self.claim_min_idle_ms = settings.queue_claim_min_idle_ms
        self.retry_base_seconds = settings.retry_base_seconds
        self.retry_max_seconds = settings.retry_max_seconds
        self.retry_max_attempts = settings.retry_max_attempts

    # --- keys ---------------------------------------------------------
    def shard_for(self, entity_id: uuid.UUID | str) -> int:
        digest = hashlib.sha256(str(entity_id).encode("utf-8")).digest()
        return int.from_bytes(digest[:4], "big") % self.shard_count

    def stream(self, shard: int) -> str:
        return f"{self.prefix}:{shard}"

    def retry_key(self, shard: int) -> str:
        return f"{self.prefix}:retry:{shard}"

    def retry_data_key(self, shard: int) -> str:
        return f"{self.prefix}:retrydata:{shard}"

    def dead_stream(self) -> str:
        return f"{self.prefix}:dead"

    def lock_key(self, shard: int) -> str:
        return f"{self.prefix}:lock:{shard}"

    # --- groups / publish ---------------------------------------------
    async def ensure_group(self, shard: int) -> None:
        try:
            await self.redis.xgroup_create(
                self.stream(shard), self.group, id="0", mkstream=True
            )
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def ensure_all_groups(self) -> None:
        for shard in range(self.shard_count):
            await self.ensure_group(shard)

    async def publish(
        self,
        *,
        tenant_id: uuid.UUID,
        entity_id: uuid.UUID,
        fact_id: uuid.UUID,
        attempts: int = 0,
        request_id: str | None = None,
    ) -> str:
        shard = self.shard_for(entity_id)
        await self.ensure_group(shard)
        fields: dict[str, Any] = {
            "tenant_id": str(tenant_id),
            "entity_id": str(entity_id),
            "fact_id": str(fact_id),
            "attempts": str(attempts),
            "request_id": request_id or request_id_var.get() or "",
        }
        fields.update(inject_trace_context())
        message_id = await self.redis.xadd(self.stream(shard), cast(Any, fields))
        return str(message_id)

    # --- consume ------------------------------------------------------
    async def read(
        self,
        shard: int,
        consumer: str,
        *,
        count: int = 1,
        block_ms: int | None = None,
    ) -> list[tuple[str, dict[str, str]]]:
        response: Any = await self.redis.xreadgroup(
            self.group,
            consumer,
            {self.stream(shard): ">"},
            count=count,
            block=block_ms,
        )
        messages: list[tuple[str, dict[str, str]]] = []
        for _stream, entries in response or []:
            for message_id, fields in entries:
                messages.append(
                    (str(message_id), {str(k): str(v) for k, v in fields.items()})
                )
        return messages

    async def ack(self, shard: int, message_id: str) -> None:
        await self.redis.xack(self.stream(shard), self.group, message_id)

    async def recover(
        self, shard: int, consumer: str, *, count: int = 10
    ) -> list[tuple[str, dict[str, str]]]:
        """Claim messages left pending by a dead consumer, oldest first."""
        pending: Any = await self.redis.xpending_range(
            self.stream(shard),
            self.group,
            min="-",
            max="+",
            count=count,
            idle=None if self.claim_min_idle_ms <= 0 else self.claim_min_idle_ms,
        )
        message_ids: list[Any] = [str(entry["message_id"]) for entry in pending]
        if not message_ids:
            return []
        claimed: Any = await self.redis.xclaim(
            self.stream(shard),
            self.group,
            consumer,
            self.claim_min_idle_ms,
            message_ids,
        )
        return [
            (str(message_id), {str(k): str(v) for k, v in fields.items()})
            for message_id, fields in claimed
        ]

    async def pending_count(self, shard: int) -> int:
        summary: Any = await self.redis.xpending(self.stream(shard), self.group)
        if not summary:
            return 0
        if isinstance(summary, dict):
            return int(summary.get("pending", 0))
        return int(summary[0])

    async def lag(self, shard: int) -> int:
        """Undelivered entries for the worker group (Redis 7 ``lag``)."""
        groups: Any = await self.redis.xinfo_groups(self.stream(shard))
        for group in groups or []:
            name = group.get("name") if isinstance(group, dict) else None
            if name != self.group:
                continue
            lag = group.get("lag") if isinstance(group, dict) else None
            if lag is not None:
                return max(0, int(lag))
            entries_read = group.get("entries-read") if isinstance(group, dict) else None
            if entries_read is not None:
                total = int(await self.redis.xlen(self.stream(shard)))
                return max(0, total - int(entries_read))
            return 0
        return 0

    # --- retries ------------------------------------------------------
    def retry_delay(self, attempts: int) -> float:
        exponent = max(0, attempts - 1)
        return min(self.retry_base_seconds * (2**exponent), self.retry_max_seconds)

    async def schedule_retry(
        self,
        shard: int,
        *,
        tenant_id: str,
        entity_id: str,
        fact_id: str,
        attempts: int,
        request_id: str | None = None,
    ) -> int:
        delay = self.retry_delay(attempts)
        due_ms = int(time.time() * 1000) + int(delay * 1000)
        data: dict[str, str] = {
            "tenant_id": tenant_id,
            "entity_id": entity_id,
            "fact_id": fact_id,
            "attempts": str(attempts),
            "request_id": request_id or request_id_var.get() or "",
        }
        data.update(inject_trace_context())
        payload = json.dumps(data)
        # Data first, then the due marker: a crash between them leaks only an
        # unused hash entry, never a retry without its payload.
        await self.redis.hset(self.retry_data_key(shard), fact_id, payload)
        await self.redis.zadd(self.retry_key(shard), {fact_id: due_ms})
        return due_ms

    async def due_retries(self, shard: int, *, limit: int = 10) -> list[dict[str, Any]]:
        now_ms = int(time.time() * 1000)
        fact_ids: list[str] = [
            str(item)
            for item in await self.redis.zrangebyscore(
                self.retry_key(shard), 0, now_ms, start=0, num=limit
            )
        ]
        if not fact_ids:
            return []
        raw_values = await self.redis.hmget(self.retry_data_key(shard), fact_ids)
        retries: list[dict[str, Any]] = []
        for fact_id, raw in zip(fact_ids, raw_values, strict=True):
            if raw is None:
                await self.redis.zrem(self.retry_key(shard), fact_id)
                continue
            payload = json.loads(raw)
            payload["fact_id"] = fact_id
            retries.append(payload)
        return retries

    async def complete_retry(self, shard: int, fact_id: str) -> None:
        await self.redis.zrem(self.retry_key(shard), fact_id)
        await self.redis.hdel(self.retry_data_key(shard), fact_id)

    async def retry_backlog(self, shard: int) -> int:
        return int(await self.redis.zcard(self.retry_key(shard)))

    async def dead_letter(
        self,
        shard: int,
        *,
        tenant_id: str,
        entity_id: str,
        fact_id: str,
        attempts: int,
        error_type: str,
        request_id: str | None = None,
    ) -> None:
        # IDs and an error class only; never fact content.
        await self.redis.xadd(
            self.dead_stream(),
            {
                "tenant_id": tenant_id,
                "entity_id": entity_id,
                "fact_id": fact_id,
                "attempts": str(attempts),
                "error": error_type,
                "shard": str(shard),
                "request_id": request_id or request_id_var.get() or "",
            },
        )

    async def dead_letter_count(self) -> int:
        return int(await self.redis.xlen(self.dead_stream()))


class ShardLeases:
    """Best-effort distributed leases so one worker consumes a shard at a time.

    A lease TTL of 0 disables leasing (single-worker deployments and tests).
    """

    def __init__(self, redis: Redis, prefix: str, consumer: str, ttl_ms: int) -> None:
        self.redis = redis
        self.prefix = prefix
        self.consumer = consumer
        self.ttl_ms = ttl_ms

    def _key(self, shard: int) -> str:
        return f"{self.prefix}:lock:{shard}"

    async def acquire(self, shard: int) -> bool:
        if self.ttl_ms <= 0:
            return True
        acquired = await self.redis.set(
            self._key(shard), self.consumer, nx=True, px=self.ttl_ms
        )
        return bool(acquired)

    async def renew(self, shard: int) -> bool:
        if self.ttl_ms <= 0:
            return True
        owner = await self.redis.get(self._key(shard))
        if owner != self.consumer:
            return False
        await self.redis.pexpire(self._key(shard), self.ttl_ms)
        return True

    async def release(self, shard: int) -> None:
        if self.ttl_ms <= 0:
            return
        owner = await self.redis.get(self._key(shard))
        if owner == self.consumer:
            await self.redis.delete(self._key(shard))
