"""OpenTelemetry setup and context propagation.

Tracing is opt-in (``OTEL_ENABLED=true``). The API starts an ``http.request``
span, injects W3C trace context into queue messages, and the worker continues
the trace as a child span. Span attributes are IDs and status values only.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.trace import Span, Status, StatusCode

from app.core.config import Settings

logger = logging.getLogger(__name__)

_PROVIDER: TracerProvider | None = None
_SERVICE_NAME: str | None = None


def _headers(raw: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    for pair in raw.split(","):
        key, separator, value = pair.partition("=")
        if separator and key.strip():
            headers[key.strip()] = value.strip()
    return headers


def configure_tracing(settings: Settings, *, service_name: str | None = None) -> None:
    """Install a global provider once per process. Safe to call repeatedly."""
    global _PROVIDER, _SERVICE_NAME

    if not settings.otel_enabled:
        return
    name = service_name or settings.otel_service_name
    if _PROVIDER is not None and _SERVICE_NAME == name:
        return

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    resource = Resource.create(
        {
            "service.name": name,
            "service.version": _app_version(),
            "deployment.environment": settings.environment,
        }
    )
    provider = TracerProvider(
        resource=resource,
        sampler=ParentBased(TraceIdRatioBased(max(0.0, min(1.0, settings.otel_sample_ratio)))),
    )
    provider.add_span_processor(
        BatchSpanProcessor(
            OTLPSpanExporter(
                endpoint=settings.otel_exporter_otlp_endpoint,
                headers=_headers(settings.otel_exporter_headers),
            )
        )
    )
    trace.set_tracer_provider(provider)
    _PROVIDER = provider
    _SERVICE_NAME = name
    logger.info("tracing_configured", extra={"event": "tracing_configured"})


def shutdown_tracing() -> None:
    global _PROVIDER
    if _PROVIDER is not None:
        _PROVIDER.shutdown()
        _PROVIDER = None


def tracer() -> trace.Tracer:
    return trace.get_tracer("memorymesh")


def attach_span(span: Span) -> object:
    return otel_context.attach(trace.set_span_in_context(span))


def detach_span(token: object) -> None:
    otel_context.detach(token)  # type: ignore[arg-type]


def inject_trace_context() -> dict[str, str]:
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier


@contextmanager
def span_from_carrier(
    carrier: Mapping[str, str] | None,
    name: str,
    *,
    attributes: Mapping[str, Any] | None = None,
) -> Iterator[Span]:
    """Continue a remote trace when a carrier is present, else start a root."""
    parent = propagate.extract(dict(carrier or {}))
    token = otel_context.attach(parent)
    try:
        with tracer().start_as_current_span(
            name, attributes=dict(attributes or {})
        ) as span:
            yield span
    finally:
        otel_context.detach(token)


def set_span_error(span: Span, exc: BaseException) -> None:
    span.record_exception(exc)
    span.set_status(Status(StatusCode.ERROR, type(exc).__name__))


def _app_version() -> str:
    try:
        from app import __version__

        return __version__
    except Exception:  # pragma: no cover - defensive
        return "unknown"
