"""Observability behavior: metrics endpoint, request-id propagation, traces."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import text

from app.core.config import Settings
from app.core.tracing import inject_trace_context, span_from_carrier
from helpers import auth_header, create_api_key


async def test_metrics_endpoint_is_public_and_exposes_series(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    body = response.text
    for name in (
        "memorymesh_http_requests",
        "memorymesh_facts_submitted",
        "memorymesh_decisions",
        "memorymesh_worker_facts_processed",
        "memorymesh_queue_lag_messages",
        "memorymesh_llm_cost_usd",
    ):
        assert name in body


async def test_write_publishes_request_id_and_trace_fields(
    client: httpx.AsyncClient,
    app: object,
    admin_engine: Any,
    test_settings: Settings,
) -> None:
    tenant = uuid.uuid4()
    plaintext, _, _ = await create_api_key(
        admin_engine,
        tenant,
        secret_key=test_settings.secret_key.get_secret_value(),
        scopes=["write"],
    )
    response = await client.post(
        "/v1/facts",
        json={"entity": "obs-srv", "attribute": "python_version", "value": "3.12"},
        headers={
            **auth_header(plaintext),
            "X-Request-ID": "obs-request-123",
            "Idempotency-Key": "obs-request-123",
        },
    )
    assert response.status_code == 202
    fact_id = uuid.UUID(response.json()["fact_id"])
    async with admin_engine.connect() as connection:
        entity_id = await connection.scalar(
            text("SELECT entity_id FROM facts WHERE id = :id"), {"id": fact_id}
        )

    queue = app.state.queue  # type: ignore[attr-defined]
    shard = queue.shard_for(entity_id)
    entries = await app.state.redis.xrange(queue.stream(shard))  # type: ignore[attr-defined]
    fields = entries[-1][1]
    assert fields["request_id"] == "obs-request-123"
    assert fields["tenant_id"] == str(tenant)
    assert fields["fact_id"] == str(fact_id)


def test_trace_context_is_injected_and_continued() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)

    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    parent_span = "00f067aa0ba902b7"
    carrier = {"traceparent": f"00-{trace_id}-{parent_span}-01"}
    with span_from_carrier(carrier, "worker.process_fact") as span:
        injected = inject_trace_context()
        assert injected["traceparent"].startswith(f"00-{trace_id}-")
        assert span.get_span_context().trace_id == int(trace_id, 16)

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    assert spans[0].parent is not None
    assert spans[0].parent.span_id == int(parent_span, 16)
