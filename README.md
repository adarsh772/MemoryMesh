# MemoryMesh

**Conflict-aware, self-hostable long-term memory for AI agents.**

Facts change. MemoryMesh keeps track of which fact is current, which is historical,
and *why* — so your agents stop confidently repeating stale information.

[![CI](https://github.com/adarsh772/MemoryMesh/actions/workflows/ci.yml/badge.svg)](https://github.com/adarsh772/MemoryMesh/actions/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)](https://fastapi.tiangolo.com/)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-green.svg)](https://www.apache.org/licenses/LICENSE-2.0)

---

## What it does

When your agent is told `server-a` runs Python 3.10 and later hears it runs
Python 3.12, a plain vector store just returns both. MemoryMesh uses a
deterministic contradiction engine, an audit trail, and an optional LLM fallback
for genuinely ambiguous cases to decide whether the new fact **replaces**,
**coexists with**, **merges into**, or is **rejected** relative to what it already
knows.

- **Append-only fact history** — the current answer and every point-in-time answer
  are preserved. Old facts are closed with `valid_to`, never overwritten.
- **Deterministic rules first** — source reliability, recency, context, and
  duplicate detection decide most conflicts without an LLM.
- **LLM only for ambiguity** — and fully optional. The stack runs end-to-end with
  `EXTRACTOR=fake`, `EMBEDDER=hashing`, and `CLASSIFIER=off`.
- **Human review queue** — low-confidence and fuzzy-attribute conflicts go to a
  reviewer instead of being guessed.
- **Fast, LLM-free read path** — `GET /v1/query` never calls an LLM, extractor,
  classifier, or embedding model.
- **Multi-tenant by design** — every row carries `tenant_id`, enforced with
  PostgreSQL row-level security and least-privilege database roles.
- **Auditable** — every decision writes an `action`, `reason`, and `method`
  (`rule`, `llm`, or `human`).
- **Built for production** — async API and workers, Redis Streams queue sharded
  by `entity_id`, idempotent writes, retries/dead-lettering, Prometheus metrics,
  OpenTelemetry tracing, Helm chart, and k6 load tests.

## Architecture at a glance

```text
Client / Agent / SDK / MCP
          │
          ▼
   FastAPI API pods (stateless)
     │                  │
     ▼                  ▼
 PostgreSQL 16      Redis 7
 + pgvector         ├─ write queue (sharded by entity_id)
 (system of record) ├─ shard leases + retries/dead letters
     ▲              ├─ read cache (current facts)
     │              └─ rate limits + classifier budget
   Workers (extract → classify → resolve)
```

**Write path (async).** `POST /v1/facts` validates the request, stores the fact
as `pending` with an idempotency key, publishes it to a Redis Stream shard, and
returns `202`. A worker extracts the assertion, runs the deterministic rules, asks
the classifier only when needed, and resolves the fact under a per-entity
transaction lock. Superseded facts get a `valid_to` and a `supersedes` relation;
every outcome appends a decision, provenance, and (when deferred) a review item.

**Resolution order** (from `app/core/rules.py`):

1. Source reliability below `LOW_RELIABILITY_THRESHOLD` → **reject**
2. No current fact → **accept**
3. Fuzzy attribute match only → **defer** to human review
4. Different context (`env`/`environment`, `region`) → **coexist**
5. Same value → **merge** provenance into the surviving fact
6. Newer with equal/higher source reliability → **replace**
7. Older observation → **historical**
8. Otherwise ambiguous → classifier (`replace | coexist | reject`), or defer to
   review when the classifier is off, over timeouts/budget, or low confidence

**Read path.** `GET /v1/query` resolves the entity under tenant RLS and serves
current facts from a per-entity Redis cache (with a Postgres-checked signature so
stale reads can't slip through after a replacement). `as_of` queries always use
PostgreSQL and the half-open validity window `valid_from <= as_of < valid_to`.
Entity history and fact explanations are available for full auditability.

## Quick start (Docker Compose)

**Requirements:** Docker with Compose.

```bash
cp .env.example .env
# Edit .env: set a strong SECRET_KEY and POSTGRES_PASSWORD at minimum.
docker compose up -d --build
```

Compose starts PostgreSQL + pgvector, Redis, a one-shot migration, a bootstrap job
that creates the first API key, the API, and a worker.

| What | Where |
| --- | --- |
| REST API | <http://localhost:8000> |
| Interactive API docs (Swagger UI) | <http://localhost:8000/docs> |
| Admin console | <http://localhost:8000/admin/> |
| Prometheus metrics | <http://localhost:8000/metrics> |
| Bootstrap API key | `./.memorymesh/api_key.json` |

```bash
cat .memorymesh/api_key.json   # contains the plaintext key (created once)
```

> Never commit `.env` or `.memorymesh/` — both are git-ignored.

The default stack needs **no LLM**. To enable LLM-backed extraction,
classifications, or OpenAI embeddings, set `LLM_API_KEY` and switch `EXTRACTOR`,
`CLASSIFIER`, and/or `EMBEDDER` in `.env` (see [Configuration](#configuration)).

## Local development

**Requirements:** Python 3.12, [uv](https://docs.astral.sh/uv/), Docker. Node.js 20+
is only needed for the admin console.

```bash
uv sync
cp .env.example .env                      # set SECRET_KEY, then adjust as needed
docker compose up -d postgres redis       # or use your own Postgres + Redis
uv run alembic upgrade head

# create an API key out of band (prints the plaintext key once)
uv run python -m app.cli create-key --name local-admin --scopes read,write,admin \
  --output .memorymesh/api_key.json
```

Then run the API and at least one worker in separate terminals:

```bash
uv run uvicorn app.main:app --reload
uv run python -m app.worker
```

Other useful commands:

```bash
uv run pytest -q                                                # test suite
uv run ruff check .                                             # lint
uv run mypy app && uv run mypy memorymesh                       # type checks
uv run python -m benchmarks.evaluate_conflicts --threshold 0.90 # conflict benchmark
uv run alembic upgrade head && uv run alembic check             # migrations
uv run python -m app.cli requeue-pending                        # requeue stuck writes
```

## Usage

### Raw HTTP

```bash
export MEMORYMESH_API_KEY="mm_..."   # from .memorymesh/api_key.json

# 1. Add a fact (asynchronous: returns 202 with a fact_id)
curl -s -X POST http://localhost:8000/v1/facts \
  -H "Authorization: Bearer $MEMORYMESH_API_KEY" \
  -H "Idempotency-Key: deploy-2026-03-01-server-a" \
  -H "Content-Type: application/json" \
  -d '{
        "entity": "server-a",
        "entity_type": "server",
        "attribute": "python_version",
        "value": "3.10",
        "source": "deploy-log",
        "observed_at": "2026-02-01T10:00:00Z"
      }'

# 2. A worker resolves it; query the current answer
curl -s "http://localhost:8000/v1/query?entity=server-a&attribute=python_version" \
  -H "Authorization: Bearer $MEMORYMESH_API_KEY"
```

Add `3.12` as a newer observation from the same source and the worker replaces
`3.10`: the old fact is closed with `valid_to` and the new fact becomes current.
Query with `as_of=2026-02-15T00:00:00Z` to see the historical answer. See
[`docs/API.md`](docs/API.md) for the full request/response contract.

### Python SDK

The SDK lives in [`memorymesh/`](memorymesh) and is a thin HTTP client — no local
resolution or model calls.

```python
from memorymesh import Client

with Client("http://localhost:8000", "mm_...") as client:
    client.add("server-a", "python_version", "3.10", source="deploy-log",
               observed_at="2026-02-01T10:00:00Z")
    client.add("server-a", "python_version", "3.12", source="deploy-log",
               observed_at="2026-03-01T10:00:00Z")

    current = client.query("server-a", "python_version")
    past = client.as_of("server-a", "python_version", when="2026-02-15T00:00:00Z")
    timeline = client.history("server-a")
    explanation = client.explain(current["facts"][0]["id"])
```

`AsyncClient` exposes the same surface for async applications. Methods: `add`,
`query`, `as_of`, `history`, `explain`, `stats`, `conflicts`, `resolve`.

> Writes are asynchronous. `client.add(...)` returns `pending`; the worker resolves
> the fact shortly after. In the example above, issue the second write before
> querying so the worker can process both in order.

### MCP (for MCP-capable agents)

MemoryMesh ships a JSON-RPC-over-stdio MCP server (`python -m app.mcp`) that talks
only to the REST API and inherits the same auth, tenancy, and rate limits.

```json
{
  "mcpServers": {
    "memorymesh": {
      "command": "uv",
      "args": ["run", "python", "-m", "app.mcp"],
      "env": {
        "MEMORYMESH_URL": "http://localhost:8000",
        "MEMORYMESH_API_KEY": "mm_..."
      }
    }
  }
}
```

Tools: `memory_add`, `memory_query`, `memory_history`, `memory_explain`. See
[`docs/MCP Connection.md`](docs/MCP%20Connection.md).

### LangChain / LangGraph

[`app/integrations/langchain.py`](app/integrations/langchain.py) provides
`MemoryMeshStore` (`add`, `query`, `as_of`, `history`, `explain`) plus optional
`langchain_tools` / `async_langchain_tools` and a `memorymesh_tool_node` helper.
`langchain-core` and `langgraph` are imported lazily and are not required to run
MemoryMesh.

## API overview

All `/v1` routes require `Authorization: Bearer <api_key>` with scopes `read`,
`write`, or `admin`. Writes accept an `Idempotency-Key` header (or
`idempotency_key` in the body) and are unique per tenant.

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/v1/facts` | Add a fact (async; `202` + `fact_id`) |
| `GET` | `/v1/query` | Current or point-in-time answer (`entity`, `attribute`, `as_of`, `context`) |
| `GET` | `/v1/entities/{id}/history` | Full timeline with decisions and relations |
| `GET` | `/v1/facts/{id}/explain` | Audit trail, provenance, source, confidence breakdown |
| `GET` | `/v1/conflicts` | Review queue (`open`, `resolved`, or `all`) |
| `POST` | `/v1/conflicts/{id}/resolve` | Human decision: `replace`, `coexist`, or `reject` |
| `GET` | `/v1/stats` | Usage metrics from the `usage_events` ledger |
| `GET` | `/v1/whoami` | Resolved tenant, key, and scopes |
| `GET` | `/healthz`, `/readyz` | Liveness and readiness probes |
| `GET` | `/metrics` | Prometheus metrics (keep private) |

## Configuration

Copy [`.env.example`](.env.example) to `.env`; every setting is documented there.
The most important switches:

| Variable | Default | Notes |
| --- | --- | --- |
| `ENVIRONMENT` | `local` | `production` enforces a real `SECRET_KEY`, `DB_APP_ROLE`, and LLM key when enabled |
| `SECRET_KEY` | — | Generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `DATABASE_URL` / `REDIS_URL` | local Compose values | Async SQLAlchemy + Redis URLs |
| `EXTRACTOR` | `fake` | `fake` (deterministic pass-through) or `llm` |
| `EMBEDDER` | `hashing` | `hashing` (local, deterministic) or `openai` (attribute names only) |
| `CLASSIFIER` | `off` | `off` (defer to review), `fake`, or `llm` |
| `CLASSIFIER_DAILY_BUDGET` | `500` | Per-tenant daily LLM classification cap |
| `QUERY_CACHE_TTL_SECONDS` | `30` | Current-fact cache lifetime; `0` disables cache writes |
| `RATE_LIMIT_REQUESTS` / `RATE_LIMIT_WINDOW_SECONDS` | `600` / `60` | Per-API-key fixed window; `429` + `Retry-After` |
| `QUEUE_SHARD_COUNT` | `8` | Entity-sharded Redis streams; fixed at deploy time |

LLM-backed components require `LLM_API_KEY` and use any OpenAI-compatible
`LLM_BASE_URL`. Untrusted fact text is fenced in `<untrusted_data>` and model
outputs are schema-validated.

## Admin console

A dependency-light **Vite + React + TypeScript** operator console lives in
[`admin/`](admin). It is served by FastAPI at `/admin/` when built, and includes:

- **Stats** — DAU, active keys, facts added, queries, conflicts resolved
- **Review Queue** — inspect open conflicts and resolve with a mandatory reason
- **Entity Timeline** — facts, statuses, validity windows, decisions, relations
- **Graph View** — SVG graph of facts and `supersedes` / `contradicts` relations

```bash
cd admin
npm ci
npm run build     # emits admin/dist, served at http://localhost:8000/admin/
```

In development, `npm run dev` proxies `/v1`, `/healthz`, and `/readyz` to
`http://127.0.0.1:8000`. The console stores the API key in browser `localStorage`,
so treat it as an operator tool behind TLS/SSO. See
[`admin/README.md`](admin/README.md) for details.

## Project structure

```text
app/
  api/            FastAPI routes, schemas, auth, serializers
  core/           rules, resolver, retrieval, candidates, scoring, cache,
                  embedding, security, logging, metrics, tracing, config
  agents/         extractor + LLM extractor, classifier
  db/             async SQLAlchemy models + session (RLS-aware)
  queue/          Redis Streams sharded queue
  worker/         queue consumer (lease, retry, reclaim, dead-letter)
  mcp/            MCP stdio server
  integrations/   LangChain / LangGraph adapter
  cli.py          create-key and requeue-pending operations
alembic/          schema migrations (initial + write path + engine + retrieval)
memorymesh/       Python SDK (Client, AsyncClient)
admin/            Admin console (React + TypeScript + Vite)
deploy/           Helm chart + Prometheus alert/scrape examples
benchmarks/       Labeled conflict benchmark (evaluate_conflicts.py)
load/             k6 load scenarios (read, mixed)
tests/            Unit, integration, concurrency, chaos, SDK/MCP, security tests
docs/             Product, architecture, API, setup, deployment, and QA docs
```

## Testing and quality

The test suite covers deterministic rules, confidence scoring, the contradiction
engine, the classifier and prompt-injection fencing, point-in-time queries,
cache invalidation, a **no-LLM-on-read-path** gate, RLS and tenant isolation,
append-only enforcement, auth/rate limits, worker retries and dead-lettering,
worker-kill chaos recovery, concurrency convergence, SDK/MCP end-to-end flows,
the LangChain adapter, observability, and migrations.

`uv run pytest -q` provisions an embedded PostgreSQL 16 + pgvector via `pgserver`
and uses `fakeredis`, so **no Docker is required** for tests. Set
`TEST_DATABASE_URL` to run against an external database instead.

The labeled conflict benchmark (`benchmarks/evaluate_conflicts.py`) fails CI if
per-class accuracy drops below the threshold (90% in CI). k6 load scenarios live
in [`load/k6/`](load/k6); targets are p95 read latency under 50 ms at 1,000 req/s.
CI runs lint, type checks, the benchmark, the full test suite, migration checks,
the admin build, a Docker build, dependency audit, and secret scanning (gitleaks).

## Deployment and operations

- **Docker image** — multi-stage [`Dockerfile`](Dockerfile) builds the admin,
  installs runtime-only dependencies, and runs as non-root UID `10001`.
- **Docker Compose** — good for a small self-hosted install; see
  [`docker-compose.yml`](docker-compose.yml).
- **Helm** — [`deploy/helm/memorymesh`](deploy/helm/memorymesh) deploys API,
  workers, migration hook, ingress, HPA, and ServiceMonitors. Postgres and Redis
  are expected to be managed services.
- **Observability** — Prometheus metrics on the API (`/metrics`) and worker
  (`9101`), ready-to-load alerts in
  [`deploy/prometheus/alerts.yml`](deploy/prometheus/alerts.yml), and opt-in OTLP
  tracing (`OTEL_ENABLED=true`) with trace context propagated through the queue.
- **Security** — hashed API keys at rest, scoped keys, PostgreSQL RLS +
  least-privilege `memorymesh_app` role enforcing append-only facts, rate limits,
  LLM budgets, and structured logs that never include fact contents or secrets.

Full runbooks (queue lag, dead letters, backups/restore, upgrades, key rotation)
are in
[`docs/16. Deployment & Operations.md`](docs/16.%20Deployment%20%26%20Operations.md).

## Documentation

| Document | Contents |
| --- | --- |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Write/read paths, contradiction engine, concurrency, scaling |
| [`docs/API.md`](docs/API.md) | REST contract, idempotency, errors, examples |
| [`docs/Setup.md`](docs/Setup.md) | Local setup, worker, engine, SDK/MCP settings, RLS |
| [`docs/DATABASE.md`](docs/DATABASE.md) | Schema and data model |
| [`docs/Testing & QA.md`](docs/Testing%20%26%20QA.md) | Test coverage, chaos, benchmark, load targets |
| [`docs/16. Deployment & Operations.md`](docs/16.%20Deployment%20%26%20Operations.md) | Production image, Compose, Helm, metrics, alerts, runbooks |
| [`docs/MCP Connection.md`](docs/MCP%20Connection.md) | MCP tools and client config |
| [`docs/Integrations.md`](docs/Integrations.md) | SDK, MCP, LangChain, observability |
| [`docs/Authentication & Security.md`](docs/Authentication%20%26%20Security.md) | Auth, tenancy, secrets, rate limits |
| [`docs/AGENTS.md`](docs/AGENTS.md) | Internal agent design (extractor, candidates, rules, classifier, resolver) |

## Contributing

1. Read [`AGENTS.md`](AGENTS.md) and the relevant docs in [`docs/`](docs).
2. Follow the workflow in [`docs/Feature Development.md`](docs/Feature%20Development.md):
   failing tests first, smallest passing change, docs updated with contract changes.
3. Run before opening a PR:

   ```bash
   uv run pytest -q
   uv run ruff check .
   uv run mypy app && uv run mypy memorymesh
   uv run alembic upgrade head && uv run alembic check
   ```

Non-negotiables: facts are append-only; every query is tenant-scoped and RLS
enforced; the read path never calls an LLM; writes go through the entity-sharded
queue and are idempotent; every decision writes an audit row; never log fact
contents or secrets; schema changes need an Alembic migration.

## License

Apache-2.0. See [`pyproject.toml`](pyproject.toml).
