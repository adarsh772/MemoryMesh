# Setup

## Requirements

Python 3.12, uv, Docker, Postgres 16 with pgvector, Redis 7.

## Local

1. cp .env.example .env (DATABASE_URL, REDIS_URL, LLM_API_KEY, SECRET_KEY)
2. docker compose up -d postgres redis
3. uv sync
4. uv run alembic upgrade head
5. uv run uvicorn app.main:app --reload
6. uv run python -m app.worker

## Verify

GET /healthz returns 200. `uv run pytest -q` passes.

## Write path and worker

`POST /v1/facts` commits the fact as `pending` and publishes a job to a Redis
Stream. The API returns `202` as soon as the job is queued; it never resolves
conflicts synchronously. Run at least one worker:

```bash
uv run python -m app.worker
```

The worker extracts the fact, then resolves it against current facts for the
same entity + attribute. It writes one disposition (`accept`, `replace`,
`merge`, `historical`, `coexist`, `reject`, or `defer`), closes `valid_to` for
superseded facts, appends provenance and a decision audit row, and opens a
review item when the case is ambiguous. `raw_text` that contradicts the
submitted assertion rejects the fact with an audit row. It is safe to run
several workers: streams are sharded by `entity_id`, a shard is leased so one
worker processes it at a time, and resolution takes a per-entity advisory lock.
Failures retry with exponential backoff, then go to a dead-letter stream while
the fact stays `pending`.

Queue settings (see `.env.example`):

| Variable | Default | Meaning |
| --- | --- | --- |
| `QUEUE_SHARD_COUNT` | 8 | Number of entity shards (`memorymesh:facts:<shard>`) |
| `QUEUE_GROUP` | workers | Redis consumer group |
| `QUEUE_SHARD_LEASE_MS` | 30000 | Lease TTL per shard; 0 disables leasing |
| `QUEUE_CLAIM_MIN_IDLE_MS` | 60000 | Idle time before a stranded message is reclaimed |
| `QUEUE_RECOVER_INTERVAL_SECONDS` | 5 | How often to reclaim pending messages |
| `WORKER_POLL_SECONDS` | 0.2 | Idle sleep |
| `RETRY_BASE_SECONDS` / `RETRY_MAX_SECONDS` | 2 / 300 | Backoff bounds |
| `RETRY_MAX_ATTEMPTS` | 5 | Attempts before dead-lettering |

### Contradiction engine

| Variable | Default | Meaning |
| --- | --- | --- |
| `LOW_RELIABILITY_THRESHOLD` | 0.2 | Sources below this are rejected |
| `DEFAULT_SOURCE_RELIABILITY` | 0.5 | Used when a source has no reliability |
| `RECENCY_HALF_LIFE_DAYS` | 180 | Recency contribution to confidence |
| `FUZZY_ATTRIBUTE_THRESHOLD` | 0.82 | Minimum cosine similarity for fuzzy review |
| `FUZZY_CANDIDATE_LIMIT` | 3 | Max fuzzy candidates returned |
| `EMBEDDER` | hashing | `hashing` (local, deterministic) or `openai` |
| `EMBEDDING_MODEL` | text-embedding-3-small | Used when `EMBEDDER=openai` |
| `CLASSIFIER` | off | `off` (review), `fake` (demo), or `llm` |
| `CLASSIFIER_MODEL` | gpt-4o-mini | Model for `CLASSIFIER=llm` |
| `CLASSIFIER_TIMEOUT_SECONDS` | 10 | Per-call timeout |
| `CLASSIFIER_MIN_CONFIDENCE` | 0.7 | Below this, defer to review |
| `CLASSIFIER_DAILY_BUDGET` | 500 | Per-tenant calls per UTC day; negative disables |
| `CLASSIFIER_CACHE_TTL_SECONDS` | 604800 | Fact-pair cache lifetime |

Fuzzy matching embeds only the attribute name. With `EMBEDDER=hashing`, the
vector is deterministic and requires no network. `CLASSIFIER=off` is the safe
default: ambiguous and fuzzy cases become `open` conflicts. The classifier is
only called for ambiguous same-attribute pairs, never for fuzzy attribute
renames (those go straight to review) and never for facts the rules can decide.
`LLM_API_KEY` is required for `CLASSIFIER=llm` and `EMBEDDER=openai`.

### Extractors

`EXTRACTOR=fake` (default) is a deterministic pass-through used locally and in
tests. `EXTRACTOR=llm` calls an OpenAI-compatible chat completions endpoint and
requires `LLM_API_KEY`; configure `LLM_BASE_URL`, `LLM_MODEL`, and
`LLM_TIMEOUT_SECONDS`. Untrusted input is fenced inside `<untrusted_data>` tags
and the response is schema-validated, so instructions embedded in `raw_text`
cannot change the output shape. Facts without `raw_text` skip the extractor, so
only facts that carry untrusted text cost a model call. The read path never
calls an LLM.

### Read path and rate limits

| Variable | Default | Meaning |
| --- | --- | --- |
| `QUERY_CACHE_TTL_SECONDS` | 30 | Current-fact cache lifetime per entity; `0` disables writes |
| `RATE_LIMIT_REQUESTS` | 600 | Requests allowed per API key per window; `0` disables |
| `RATE_LIMIT_WINDOW_SECONDS` | 60 | Fixed-window length |
| `RATE_LIMIT_PREFIX` | memorymesh:ratelimit | Redis key prefix |

`GET /v1/query` caches the current fact set per entity and invalidates it after
every accepted write, replacement, merge, and human review. `as_of` queries
always use Postgres. Rate limits are per API key and return `429` with
`Retry-After`; if Redis is down the limiter fails open.

### SDK, MCP, and LangChain/LangGraph

The SDK lives in `memorymesh/` and needs no extra dependencies:

```python
from memorymesh import Client

with Client("http://localhost:8000", "mm_...") as client:
    client.add("server-a", "python_version", "3.12")
    print(client.query("server-a", "python_version"))
```

Run the MCP stdio server with `uv run python -m app.mcp` and the environment in
`docs/MCP Connection.md`. The optional LangChain adapter is
`app.integrations.langchain.MemoryMeshStore`; install `langchain-core` only if
you need `langchain_tools`, and `langgraph` only for `memorymesh_tool_node`.

## Database roles and RLS

The first migration creates a non-superuser role `memorymesh_app` and grants it
least-privilege access: it may insert facts and update only `valid_to`, `status`,
`confidence`, `version`, and the derived `attribute_embedding`. It cannot write a
fact's `value`, and it has no DELETE on facts, relations, decisions, or
provenance. Triggers reject those writes even for the table owner. `conflicts`
rows may be updated so the review queue can be resolved.

Every request runs `SET LOCAL ROLE memorymesh_app` and sets `app.tenant_id` for
the transaction, so row-level security applies even when the connecting role is
a superuser. The connecting role must therefore be a member of
`memorymesh_app`. Set `DB_APP_ROLE=` (empty) only when the app connects directly
as the least-privilege role.

## Testing

`uv run pytest -q` provisions an embedded PostgreSQL 16 + pgvector server via
the `pgserver` dev dependency, so no Docker is required. To use an external
database instead, set `TEST_DATABASE_URL`; the connecting role needs permission
to create databases, extensions, and roles.

## Rules

Never commit `.env`. Use separate keys for dev and prod.

