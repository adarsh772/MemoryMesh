# Architecture

Client/Agent -> API pods (stateless) -> Postgres (facts) + Redis (cache + queue)
-> Workers (extract, classify, resolve)

## Write path (async)

POST /v1/facts -> auth + validate -> one transaction: upsert entity/source and
insert the fact as `pending` with an idempotency key and request hash -> commit
-> publish to a Redis Stream sharded by `entity_id` -> 202.

Worker: consumer group `workers`; each shard is leased so one worker reads it at
a time. Messages left pending by a crashed consumer are reclaimed (XCLAIM).
Retries use a per-shard sorted set plus payload hash with exponential backoff;
while a shard has parked retries, new messages for that shard wait so
per-entity order is preserved. The worker runs the extractor (deterministic fake
or LLM), then resolves the fact in one transaction: if it is still `pending`
and matches the extracted fact, the contradiction engine decides. A message is
acknowledged only after the decision, retry scheduling, or dead-lettering is
recorded.

## Contradiction engine (async)

1. **Candidate finder**: current facts (`status IN ('active','disputed')`,
   `valid_to IS NULL`) for the same tenant + entity + attribute, exact SQL
   first. Only when that set is empty, pgvector compares attribute-name
   embeddings and surfaces fuzzy matches for human review. Values are never
   embedded or sent to the classifier's vector provider.
2. **Rules** (pure, `app/core/rules.py`): low-trust reject, accept, fuzzy defer,
   context coexist, duplicate merge, newer/trusted replace, older historical.
   Ambiguous pairs go to the classifier.
3. **Classifier**: one strict-JSON call (`replace|coexist|reject`) with both
   facts fenced in `<untrusted_data>`. Results are cached by fact-pair hash,
   capped by a per-tenant daily Redis budget, and bounded by a timeout. Invalid
   output, budget exhaustion, or confidence below the threshold defers to
   review. Classification happens before the resolution transaction.
4. **Resolver**: re-evaluates against fresh candidates under a transaction
   advisory lock keyed by tenant + entity + attribute. It closes `valid_to`,
   inserts relations, appends provenance and a `decisions` audit row, computes
   confidence, and creates a `conflicts` row for deferrals. A classifier result
   is applied only if the fresh fact-pair hash still matches; otherwise the
   item defers rather than acting on stale state.
5. **Review queue**: `GET /v1/conflicts`, `POST /v1/conflicts/{id}/resolve`.
   Humans can replace/coexist/reject; the resolver applies it under the same
   lock and writes a `method: "human"` decision.

The resolver invalidates the entity's cached read state (and the tenant's
conflict list) after commit. Cache invalidation is best-effort; the next read
recomputes from Postgres.

## Read path (fast)

`GET /v1/query` resolves the entity under tenant RLS, then serves the current
fact set from a Redis entry keyed by tenant + entity. A miss reads all open
current facts from Postgres once and caches the serialized set; attribute and
context filters (subset JSON match) are applied in memory, so one entry serves
many queries. The entry stores a `(count, sum(version))` signature checked
against Postgres before use, so a commit that raced the best-effort delete
cannot leave a stale current answer. `as_of` requests always use the indexed
validity window `valid_from <= as_of < valid_to` and never read the current
cache.

Writes and human resolutions delete the entity cache entry after commit, so a
replacement cannot leave the old current fact in cache. Cache reads and writes
are best-effort: a Redis outage degrades to Postgres rather than failing a read.
No LLM, classifier, extractor, or embedding call is made anywhere on this path;
`tests/test_query.py` fails if one is attempted.

`GET /v1/entities/{id}/history` and `GET /v1/facts/{id}/explain` read facts,
decisions, provenance, relations, and sources under the same tenant scope.
History accepts an entity name or UUID; explain recomputes the confidence
components from stored inputs so the audit trail is self-describing.

`GET /v1/stats` aggregates the `usage_events` ledger (DAU, active keys, facts
added, queries, conflicts resolved). The ledger is fed by authentication before
route handling, so stats do not depend on a separate analytics service.

Per-API-key fixed-window counters live in Redis. The limiter returns `429` with
`Retry-After` and fails open if Redis is unavailable.

## Integrations

- `memorymesh.Client` / `AsyncClient`: thin HTTP SDK; no local resolution or
  model calls.
- `app/mcp`: JSON-RPC over stdio, implemented as a thin SDK client of the REST
  API. It has no database access and inherits auth and rate limits.
- `app/integrations/langchain.py`: `MemoryMeshStore` (add/query/as_of/history/
  explain) plus optional LangChain tools and a LangGraph `ToolNode` factory.

## Concurrency

- One worker per entity shard at a time (lease), so per-entity order holds.
- The resolver serializes conflicting facts for a tenant + entity + attribute
  with `pg_advisory_xact_lock`; concurrent processing converges to the serial
  outcome.
- Idempotency keys plus a `pending`-only state transition make reprocessing a no-op.
- Failures retry with backoff, then go to a dead-letter stream; the fact stays `pending`.
- Optimistic locking via `version` when a row's confidence or window changes.

## Scaling stages

1. Single Postgres + Redis + one worker 2. Partitioned queue, multiple workers
2. Cache + read replicas 4. Shard by tenant only when needed

## Observability

Prometheus metrics (queue lag, decision counts, latency), OpenTelemetry traces, structured logs.
