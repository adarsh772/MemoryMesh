"""Prometheus metrics shared by the API and worker.

Labels are deliberately small-cardinality: route templates (not raw paths),
decision actions, and model names. Fact values, entities, tenants, and API keys
never become labels.
"""

from __future__ import annotations

from typing import Any

from prometheus_client import Counter, Gauge, Histogram

HTTP_REQUESTS = Counter(
    "memorymesh_http_requests_total",
    "HTTP requests handled by the API.",
    ["method", "route", "status"],
)
HTTP_DURATION = Histogram(
    "memorymesh_http_request_duration_seconds",
    "HTTP request latency.",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)
FACTS_SUBMITTED = Counter(
    "memorymesh_facts_submitted_total",
    "Facts accepted by the write API.",
    ["replayed"],
)
DECISIONS = Counter(
    "memorymesh_decisions_total",
    "Fact dispositions written by the resolver.",
    ["action", "method"],
)
WORKER_PROCESSED = Counter(
    "memorymesh_worker_facts_processed_total",
    "Fact jobs processed by the worker.",
    ["outcome"],
)
WORKER_DURATION = Histogram(
    "memorymesh_worker_fact_duration_seconds",
    "Fact job processing latency.",
    ["outcome"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
QUEUE_LAG = Gauge(
    "memorymesh_queue_lag_messages",
    "Stream entries not yet delivered to the worker group.",
    ["shard"],
)
QUEUE_PENDING = Gauge(
    "memorymesh_queue_pending_messages",
    "Delivered but unacknowledged stream entries.",
    ["shard"],
)
QUEUE_RETRY_BACKLOG = Gauge(
    "memorymesh_queue_retry_backlog",
    "Parked retries waiting for their due time.",
    ["shard"],
)
QUEUE_DEAD_LETTERS = Gauge(
    "memorymesh_queue_dead_letters",
    "Entries in the dead-letter stream.",
)
DEPENDENCY_READY = Gauge(
    "memorymesh_dependency_ready",
    "1 when the last readiness probe for a dependency succeeded.",
    ["dependency"],
)
LLM_CALLS = Counter(
    "memorymesh_llm_calls_total",
    "Calls to an LLM or embedding provider.",
    ["kind", "model", "status"],
)
LLM_TOKENS = Counter(
    "memorymesh_llm_tokens_total",
    "Provider-reported tokens.",
    ["kind", "model", "token_type"],
)
LLM_COST = Counter(
    "memorymesh_llm_cost_usd_total",
    "Estimated provider spend in USD.",
    ["kind", "model"],
)
LLM_BUDGET_EXHAUSTED = Counter(
    "memorymesh_llm_budget_exhausted_total",
    "Calls skipped because a per-tenant budget was exhausted.",
    ["kind"],
)


def record_http(method: str, route: str, status: int, duration_seconds: float) -> None:
    HTTP_REQUESTS.labels(method=method, route=route, status=str(status)).inc()
    HTTP_DURATION.labels(method=method, route=route).observe(duration_seconds)


def record_fact_submitted(*, replayed: bool) -> None:
    FACTS_SUBMITTED.labels(replayed="true" if replayed else "false").inc()


def record_decision(action: str, method: str) -> None:
    DECISIONS.labels(action=action, method=method).inc()


def record_dependency(dependency: str, ready: bool) -> None:
    DEPENDENCY_READY.labels(dependency=dependency).set(1 if ready else 0)


def record_worker_outcome(outcome: str, duration_seconds: float) -> None:
    WORKER_PROCESSED.labels(outcome=outcome).inc()
    WORKER_DURATION.labels(outcome=outcome).observe(max(0.0, duration_seconds))


def record_llm_call(*, kind: str, model: str | None, status: str) -> None:
    LLM_CALLS.labels(kind=kind, model=model or "unknown", status=status).inc()


def record_llm_usage(
    *,
    kind: str,
    model: str | None,
    body: Any,
    input_cost_per_million: float = 0.0,
    output_cost_per_million: float = 0.0,
) -> None:
    """Read OpenAI-compatible ``usage`` without ever inspecting content."""
    if not isinstance(body, dict):
        return
    usage = body.get("usage")
    if not isinstance(usage, dict):
        return
    prompt = _as_int(usage.get("prompt_tokens", usage.get("input_tokens", 0)))
    completion = _as_int(usage.get("completion_tokens", usage.get("output_tokens", 0)))
    label_model = model or "unknown"
    if prompt:
        LLM_TOKENS.labels(kind=kind, model=label_model, token_type="input").inc(prompt)
    if completion:
        LLM_TOKENS.labels(kind=kind, model=label_model, token_type="output").inc(
            completion
        )
    cost = (
        prompt * max(0.0, input_cost_per_million)
        + completion * max(0.0, output_cost_per_million)
    ) / 1_000_000
    if cost > 0:
        LLM_COST.labels(kind=kind, model=label_model).inc(cost)


def record_budget_exhausted(*, kind: str) -> None:
    LLM_BUDGET_EXHAUSTED.labels(kind=kind).inc()


def _as_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0
