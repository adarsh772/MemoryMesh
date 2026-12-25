"""Worker process entrypoint (``python -m app.worker``)."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys

from prometheus_client import start_http_server
from redis.asyncio import Redis

from app.agents.extractor import build_extractor
from app.core.config import get_settings
from app.core.logging import configure_logging, request_id_var
from app.core.tracing import configure_tracing, shutdown_tracing
from app.db.session import create_engine, create_session_factory
from app.queue.streams import FactQueue
from app.worker.worker import FactWorker

logger = logging.getLogger(__name__)


def _install_signal_handlers(loop: asyncio.AbstractEventLoop, stop: asyncio.Event) -> None:
    try:
        loop.add_signal_handler(signal.SIGINT, stop.set)
        loop.add_signal_handler(signal.SIGTERM, stop.set)
        return
    except (NotImplementedError, AttributeError):  # pragma: no cover - Windows
        pass

    def handler(_signum: int, _frame: object) -> None:
        loop.call_soon_threadsafe(stop.set)

    signal.signal(signal.SIGINT, handler)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, handler)


async def main() -> int:
    settings = get_settings()
    settings.ensure_production_safe()
    configure_logging(settings)
    configure_tracing(settings, service_name="memorymesh-worker")
    request_id_var.set(f"worker:{os.getpid()}")

    if settings.metrics_enabled and settings.worker_metrics_port > 0:
        try:
            start_http_server(
                settings.worker_metrics_port,
                addr=settings.worker_metrics_bind,
            )
        except OSError as exc:
            logger.warning(
                "worker_metrics_server_failed",
                extra={
                    "event": "worker_metrics_server_failed",
                    "error_type": type(exc).__name__,
                },
            )

    engine = create_engine(settings)
    session_factory = create_session_factory(engine)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    queue = FactQueue(redis, settings)
    worker = FactWorker(
        settings=settings,
        session_factory=session_factory,
        queue=queue,
        extractor=build_extractor(settings),
    )

    stop = asyncio.Event()
    _install_signal_handlers(asyncio.get_running_loop(), stop)

    try:
        await worker.run(stop)
    finally:
        await worker.aclose()
        await redis.aclose()
        await engine.dispose()
        aclose = getattr(worker.extractor, "aclose", None)
        if aclose is not None:
            await aclose()
        shutdown_tracing()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
