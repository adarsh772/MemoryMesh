"""FastAPI application factory and process entrypoint."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from redis.asyncio import Redis

from app import __version__
from app.api.routes import (
    conflicts,
    facts,
    health,
    history,
    metrics,
    query,
    stats,
    whoami,
)
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, request_id_var
from app.core.metrics import record_http
from app.core.tracing import (
    attach_span,
    configure_tracing,
    detach_span,
    set_span_error,
    shutdown_tracing,
    tracer,
)
from app.core.usage import UsageBuffer
from app.db.session import create_engine, create_session_factory
from app.queue.streams import FactQueue

logger = logging.getLogger("app.http")


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_tracing(app.state.settings, service_name="memorymesh-api")
    yield
    await app.state.usage.stop()
    shutdown_tracing()
    await app.state.redis.aclose()
    await app.state.engine.dispose()


def create_app(settings: Settings | None = None, redis_client: Redis | None = None) -> FastAPI:
    settings = settings or get_settings()
    settings.ensure_production_safe()
    configure_logging(settings)

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        lifespan=_lifespan,
    )

    engine = create_engine(settings)
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)
    app.state.usage = UsageBuffer(app.state.session_factory, settings)
    if redis_client is None:
        redis_client = Redis.from_url(settings.redis_url, decode_responses=True)
    app.state.redis = redis_client
    app.state.queue = FactQueue(redis_client, settings)

    @app.middleware("http")
    async def request_context(request: Request, call_next: object) -> Response:
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        request.state.request_id = request_id
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status_code = 500
        span = tracer().start_span(
            "http.request",
            attributes={
                "http.method": request.method,
                "http.target": request.url.path,
                "request.id": request_id,
            },
        )
        context_token = attach_span(span)
        try:
            response: Response = await call_next(request)  # type: ignore[operator]
            status_code = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        except Exception as exc:
            set_span_error(span, exc)
            raise
        finally:
            detach_span(context_token)
            span.set_attribute("http.status_code", status_code)
            span.end()
            duration = time.perf_counter() - started
            route = request.scope.get("route")
            route_path = getattr(route, "path", None) or "unmatched"
            record_http(request.method, route_path, status_code, duration)
            logger.info(
                "http_request",
                extra={
                    "event": "http_request",
                    "http_method": request.method,
                    "http_path": request.url.path,
                    "http_status": status_code,
                    "duration_ms": round(duration * 1000, 2),
                    "tenant_id": getattr(request.state, "tenant_id", None),
                },
            )
            request_id_var.reset(token)

    app.include_router(health.router)
    app.include_router(metrics.router)
    app.include_router(whoami.router)
    app.include_router(facts.router)
    app.include_router(query.router)
    app.include_router(history.router)
    app.include_router(conflicts.router)
    app.include_router(stats.router)

    # Serve the built admin SPA when it exists. The assets mount is registered
    # before the catch-all so hashed files are streamed, not returned as HTML.
    admin_dist = Path(settings.admin_dist_path).resolve()
    if (admin_dist / "index.html").is_file():
        assets = admin_dist / "assets"
        if assets.is_dir():
            app.mount(
                "/admin/assets",
                StaticFiles(directory=assets),
                name="admin-assets",
            )

        @app.get("/admin", include_in_schema=False)
        @app.get("/admin/{path:path}", include_in_schema=False)
        async def admin_spa(path: str = "") -> FileResponse:
            if path:
                candidate = (admin_dist / path).resolve()
                if candidate.is_relative_to(admin_dist) and candidate.is_file():
                    return FileResponse(candidate)
            return FileResponse(admin_dist / "index.html")
    else:

        @app.get("/admin", include_in_schema=False)
        async def admin_not_built() -> Response:
            raise HTTPException(
                status_code=404,
                detail="Admin UI is not built. Run `npm ci && npm run build` in admin/.",
            )

    return app


app = create_app()
