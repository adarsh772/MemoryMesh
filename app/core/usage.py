"""Batched, best-effort usage accounting.

One row per authenticated request is useful for stats but commits on the read
path are expensive at high request rates. Records are therefore buffered in
memory and inserted in small batches. A crash can lose the last few seconds of
usage; facts and decisions are never buffered.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.models import UsageEvent
from app.db.session import apply_scope

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class UsageRecord:
    tenant_id: uuid.UUID
    api_key_id: uuid.UUID
    endpoint: str


class UsageBuffer:
    """Collect usage records and flush them without blocking the request path."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._records: list[UsageRecord] = []
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._closed = False

    def record(
        self,
        *,
        tenant_id: uuid.UUID,
        api_key_id: uuid.UUID,
        endpoint: str,
    ) -> None:
        if self._closed:
            return
        if len(self._records) >= self._settings.usage_max_buffer:
            logger.warning(
                "usage_buffer_full",
                extra={"event": "usage_buffer_full", "error_type": "buffer_full"},
            )
            return
        self._records.append(
            UsageRecord(
                tenant_id=tenant_id,
                api_key_id=api_key_id,
                endpoint=endpoint[:512],
            )
        )
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(
                self._run(self._settings.usage_flush_interval_seconds)
            )

    async def flush(self) -> int:
        """Write every currently buffered record and return the row count."""
        async with self._lock:
            batch, self._records = self._records, []
        if not batch:
            return 0
        try:
            await self._write(batch)
        except Exception as exc:
            logger.warning(
                "usage_flush_failed",
                extra={"event": "usage_flush_failed", "error_type": type(exc).__name__},
            )
            return 0
        return len(batch)

    async def stop(self) -> None:
        self._closed = True
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await self.flush()

    async def _run(self, delay: float) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            while self._records:
                await self.flush()
                if self._records and not self._closed:
                    await asyncio.sleep(self._settings.usage_flush_interval_seconds)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # never let accounting break request handling
            logger.warning(
                "usage_flush_failed",
                extra={"event": "usage_flush_failed", "error_type": type(exc).__name__},
            )
        finally:
            # A record can arrive while flush() is writing. Ensure it gets a task.
            self._task = None
            if self._records and not self._closed:
                self._task = asyncio.create_task(
                    self._run(self._settings.usage_flush_interval_seconds)
                )

    async def _write(self, batch: list[UsageRecord]) -> None:
        grouped: dict[uuid.UUID, list[UsageRecord]] = defaultdict(list)
        for item in batch:
            grouped[item.tenant_id].append(item)

        for tenant_id, records in grouped.items():
            async with self._session_factory() as session:
                async with session.begin():
                    await apply_scope(
                        session,
                        role=self._settings.db_app_role,
                        tenant_id=tenant_id,
                    )
                    session.add_all(
                        [
                            UsageEvent(
                                tenant_id=item.tenant_id,
                                api_key_id=item.api_key_id,
                                endpoint=item.endpoint,
                            )
                            for item in records
                        ]
                    )
