# API (v1, REST, JSON)

Auth: `Authorization: Bearer <api_key>` with scopes `read`, `write`, `admin`
(`admin` satisfies every scope). Writes require `write` and accept an
`Idempotency-Key` header (or `idempotency_key` in the body).

| Method | Path                                         | Purpose                                       | Status      |
| ------ | -------------------------------------------- | --------------------------------------------- | ----------- |
| POST   | /v1/facts                                    | Add a fact (async, returns 202 + fact_id)     | implemented |
| GET    | /v1/query?entity=&attribute=&as_of=&context= | Current or point-in-time answer               | implemented |
| GET    | /v1/entities/{id}/history                    | Full timeline with decisions                  | implemented |
| GET    | /v1/conflicts?status=open                    | Items needing human review                    | implemented |
| POST   | /v1/conflicts/{id}/resolve                   | Approve / reject / coexist                    | implemented |
| GET    | /v1/facts/{id}/explain                       | Why the system decided what it did            | implemented |
| GET    | /v1/stats                                    | Usage and traction numbers                    | implemented |
| GET    | /v1/whoami                                   | Resolved tenant, key, and scopes              | implemented |
| GET    | /healthz, /readyz                            | Health checks                                 | implemented |

## Add a fact

```http
POST /v1/facts
Authorization: Bearer mm_...
Idempotency-Key: deploy-2026-03-01-server-a
Content-Type: application/json

{
  "entity": "server-a",
  "entity_type": "server",
  "attribute": "python_version",
  "value": "3.12",
  "context": {"env": "prod", "region": "eu"},
  "source": "deploy-log",
  "asserted_by": "deploy-bot",
  "observed_at": "2026-03-01T10:00:00Z",
  "raw_text": "server-a now runs Python 3.12"
}
```

Required: `entity`, `attribute`, `value`. Optional: `entity_type`
(default `generic`), `context`, `source`, `asserted_by`, `observed_at`
(default now), and `raw_text`. Unknown fields are rejected (422).

`raw_text` is untrusted input for the extractor. It is stored with the fact and
never logged.

Response `202 Accepted`:

```json
{
  "fact_id": "9d0f...",
  "status": "pending",
  "idempotent_replay": false
}
```

The fact is persisted as `pending` before the queue publish, so a failed
publish (`503 write queue unavailable`) is fixed by retrying with the same
Idempotency-Key.

### Idempotency

- The same key with the same payload returns the original `fact_id` with
  `idempotent_replay: true`.
- The same key with a different payload returns `409`.
- A replay of a still-`pending` fact re-enqueues it, so a lost publish cannot
  strand the fact.
- Keys are unique per tenant.

### Processing

A worker consumes the queue, runs the extractor, then resolves the fact against
current facts for the same tenant + entity + attribute. When `raw_text` is
present, the extracted entity/attribute/value must match the submitted
assertion; otherwise the fact becomes `rejected` and an append-only `decisions`
row records the reason. Facts without `raw_text` skip the extractor entirely, so
no model call is made. Facts that keep failing are retried with exponential
backoff and then moved to the dead-letter stream (the fact stays `pending` for
replay). The read path never calls an LLM.

Resolution order (deterministic first):

1. source reliability below `LOW_RELIABILITY_THRESHOLD` -> `reject`;
2. no current fact -> `accept`;
3. fuzzy attribute match only -> `defer` to human review;
4. different `context` (`env`/`environment`, `region`) -> `coexist`;
5. same value -> `merge` provenance into the surviving fact;
6. newer and equal/higher source reliability -> `replace` (close old `valid_to`);
7. older -> `historical`;
8. otherwise ambiguous -> classifier; if it is off, times out, exceeds the
   per-tenant daily budget, or returns low confidence -> `defer`.

Every outcome writes one `decisions` row with `action`, `reason`, `method`
(`rule`, `llm`, or `human`), and `model`. Facts are never updated in place: a
replacement closes `valid_to` and the new row becomes current. `relations`
records `supersedes` or `contradicts`. Provenance rows accumulate
corroborating sources and drive `confidence` (source reliability, recency,
corroboration).

## Query facts

```http
GET /v1/query?entity=server-a&attribute=python_version&as_of=2026-03-01T09:00:00Z
Authorization: Bearer mm_...
```

Requires `read`. Parameters:

- `entity` (required): entity name or UUID.
- `attribute` (optional): exact attribute name. Omit it to return a snapshot of
  every attribute for the entity.
- `as_of` (optional): ISO-8601 instant. The answer uses the half-open validity
  window `valid_from <= as_of < valid_to`. Omit it for the current answer.
- `context` (optional): URL-encoded JSON object. It is a subset filter, so
  `{"env":"prod"}` matches a fact whose context is
  `{"env":"prod","region":"eu"}`.
- `entity_type` (optional): disambiguates a name shared by multiple types. If a
  name matches more than one type without this filter, the API returns `409`.

```json
{
  "entity": {
    "id": "4c1e...",
    "type": "server",
    "name": "server-a",
    "external_ref": null,
    "created_at": "2026-03-01T09:00:00Z"
  },
  "attribute": "python_version",
  "as_of": "2026-03-01T09:00:00Z",
  "context": null,
  "facts": [
    {
      "id": "9d0f...",
      "entity_id": "4c1e...",
      "attribute": "python_version",
      "value": "3.10",
      "context": {"env": "prod"},
      "status": "historical",
      "confidence": 0.71,
      "observed_at": "2026-02-01T10:00:00Z",
      "valid_to": "2026-03-01T10:00:00Z",
      "source_id": "c3aa...",
      "asserted_by": "deploy-bot"
    }
  ],
  "cached": false
}
```

Current answers may be served from a per-entity Redis cache. The cache entry
carries a `(fact count, sum(version))` signature checked against Postgres, so a
read that starts after a committed replacement cannot serve the old current
fact even if best-effort invalidation raced. The entry is also deleted after
every accepted write, replacement, merge, and human resolution. `as_of` answers
always read PostgreSQL directly. An unknown entity returns `404`; an entity
with no fact for the requested attribute returns `200` with an empty `facts`
list. Requests on this path never construct an extractor, classifier, or
embedding model.

## Entity history

```http
GET /v1/entities/server-a/history
GET /v1/entities/4c1e.../history?attribute=python_version
Authorization: Bearer mm_...
```

The path accepts an entity name or UUID. Requires `read`. Optional
`entity_type` and `attribute` filters. Every fact is returned, including
historical, disputed, pending, and rejected rows, ordered by attribute and
validity start:

```json
{
  "entity": {"id": "4c1e...", "type": "server", "name": "server-a", "...": "..."},
  "facts": [
    {
      "id": "9d0f...",
      "value": "3.10",
      "status": "historical",
      "observed_at": "2026-02-01T10:00:00Z",
      "valid_to": "2026-03-01T10:00:00Z",
      "decisions": [
        {"id": "...", "action": "accept", "reason": "...", "method": "rule",
         "model": null, "created_at": "..."}
      ],
      "relations": [
        {"direction": "incoming", "type": "supersedes", "other_fact_id": "...",
         "created_at": "..."}
      ]
    }
  ],
  "total": 2
}
```

## Explain a fact

```http
GET /v1/facts/9d0f.../explain
Authorization: Bearer mm_...
```

Requires `read`. Returns the fact, its entity, every audit decision, every
provenance row, incoming/outgoing relations, the source, and a confidence
breakdown:

```json
{
  "fact": {"id": "9d0f...", "value": "3.12", "status": "active", "...": "..."},
  "entity": {"id": "4c1e...", "name": "server-a", "...": "..."},
  "decisions": [{"action": "replace", "reason": "...", "method": "rule", "...": "..."}],
  "provenance": [{"contributing_fact_id": null, "source_id": "...", "method": "rule",
                  "confidence": 0.9, "...": "..."}],
  "relations": [{"direction": "outgoing", "type": "supersedes", "other_fact_id": "..."}],
  "source": {"id": "...", "name": "deploy-log", "type": "api", "reliability": 0.5},
  "confidence": {
    "stored": 0.72,
    "computed": 0.72,
    "source_reliability": 0.5,
    "recency": 1.0,
    "corroboration": 0.5,
    "corroborations": 1,
    "weights": {"source_reliability": 0.5, "recency": 0.3, "corroboration": 0.2}
  }
}
```

The `confidence` block recomputes the documented formula at request time from
the fact, source, and provenance rows, so the audit trail remains readable even
as recency changes. A missing or other-tenant fact returns `404`.

## Stats

```http
GET /v1/stats?days=30
Authorization: Bearer mm_...
```

Requires `read`. `days` is 1..365 (default 30). Values come from the
append-only `usage_events` ledger:

- `dau`: distinct API keys that made an authenticated request in the last 24 hours.
- `active_api_keys`: distinct keys with any request in the selected period.
- `facts_added`: requests to `POST /v1/facts` in the period.
- `queries`: requests to `GET /v1/query` in the period.
- `conflicts_resolved`: requests to
  `POST /v1/conflicts/{id}/resolve` in the period.
- `total_requests`: all authenticated requests that passed the rate limiter in
  the period. Requests rejected with `429` are not written to the ledger.

## List review items

```http
GET /v1/conflicts?status=open&limit=50&offset=0
Authorization: Bearer mm_...
```

`status` is `open` (default), `resolved`, or `all`; `limit` is 1..100. Requires
`read`. The response includes both facts, the engine's reason, the method, and
any human resolution:

```json
{
  "items": [
    {
      "id": "b9a2...",
      "entity_id": "4c1e...",
      "entity": "server-a",
      "attribute": "python_version",
      "status": "open",
      "reason": "newer observation but lower source reliability (0.500 < 0.950)",
      "method": "rule",
      "model": null,
      "resolution": null,
      "created_at": "2026-03-01T10:00:00Z",
      "resolved_at": null,
      "incoming": {"id": "...", "value": "3.12", "status": "disputed", "...": "..."},
      "existing": {"id": "...", "value": "3.10", "status": "active", "...": "..."}
    }
  ],
  "total": 1,
  "limit": 50,
  "offset": 0
}
```

## Resolve a review item

```http
POST /v1/conflicts/b9a2.../resolve
Authorization: Bearer mm_...
Content-Type: application/json

{"action": "replace", "reason": "same attribute after normalization; 3.12 is current"}
```

`action` is `replace`, `coexist`, or `reject`. Requires `write`. A human
decision overrides the engine, is applied in one transaction under the same
per-entity lock, writes a `decisions` row with `method: "human"`, and invalidates
the entity read cache. Returns `200` with `conflict_id`, `status`, `resolution`,
and `resolved_at`. A resolved conflict returns `409`; an unknown or other-tenant
conflict returns `404`.

## Rate limits

Limits are per API key with a fixed window (`RATE_LIMIT_REQUESTS` per
`RATE_LIMIT_WINDOW_SECONDS`, default 600/60s). Exceeding the limit returns
`429` with `Retry-After` (seconds until the window resets). Redis is the
counter store; if the limiter is unavailable, requests fail open so
authentication and database reads remain available.

## Errors

Authentication failures return `401` (with `WWW-Authenticate: Bearer`), missing
scope `403`, validation `422`, idempotency/stale conflicts `409`, rate limits
`429` with `Retry-After`, and an unavailable queue `503`. Errors currently use
FastAPI's `{"detail": ...}` shape; a normalized
`{ "error": { "code", "message" } }` envelope is planned.

## SDK and integrations

- Python: `from memorymesh import Client, AsyncClient` with `add`, `query`,
  `history`, `explain`, `stats`, `conflicts`, and `resolve`.
- MCP: `python -m app.mcp` exposes `memory_add`, `memory_query`,
  `memory_history`, and `memory_explain` over stdio.
- LangChain/LangGraph: `app.integrations.langchain.MemoryMeshStore` plus lazy
  `langchain_tools` / `memorymesh_tool_node` helpers.

See `docs/Integrations.md` and `docs/MCP Connection.md`.
