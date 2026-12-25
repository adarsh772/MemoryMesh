# MemoryMesh: Agent Instructions

MemoryMesh is a self-hostable, conflict-aware long-term memory layer for AI agents.
Built for real production users and high load, not a demo. Read `docs/` before coding.

## Stack

Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 (async) + Alembic, Postgres 16 + pgvector,
Redis Streams, pytest, k6, OpenTelemetry, Docker.

## Commands

- Install: `uv sync`
- Run API: `uv run uvicorn app.main:app --reload`
- Run worker: `uv run python -m app.worker`
- Test: `uv run pytest -q`
- Lint/types: `uv run ruff check . && uv run mypy app`
- Migrate: `uv run alembic upgrade head`

## Non-negotiable rules

1. Memory is append-only. Never UPDATE or DELETE a fact's value; close `valid_to` and insert a new row.
2. Every table has `tenant_id`. Every query filters by it (RLS enforced).
3. The read path (`/query`) must never call an LLM.
4. Writes go through the queue, partitioned by `entity_id`. No synchronous conflict resolution in the API.
5. Deterministic rules run first. The LLM is only for ambiguous cases.
6. Every decision (replace/modify/coexist/reject) writes an audit row with the reason.
7. Writes must be idempotent (`idempotency_key`).
8. Never log fact contents or secrets. Log IDs only.

## Workflow

- Work one feature at a time, following `docs/10. Feature Development.md`.
- Write the test first or alongside. No feature is done without tests.
- Schema changes need an Alembic migration. Never edit the DB by hand.
- Before finishing: run tests, lint, and types. Fix failures yourself.
- Ask before adding a new dependency or changing the architecture.

## Structure

app/api, app/core (engine, rules, retrieval), app/agents, app/db, app/worker,
app/mcp, app/integrations, memorymesh/ (Python SDK), tests/, docs/
