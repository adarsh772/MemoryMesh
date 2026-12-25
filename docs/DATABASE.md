# Database (Postgres 16 + pgvector)

All tables include `tenant_id` with row-level security.

```sql
sources(id, tenant_id, name, type, reliability numeric, created_at)

entities(id, tenant_id, type, name, external_ref, created_at)

facts(
  id, tenant_id, entity_id, attribute, value jsonb, context jsonb,
  valid_from timestamptz, valid_to timestamptz NULL,   -- NULL = currently valid
  confidence numeric, status text,   -- pending|active|historical|rejected|disputed
  source_id, asserted_by, embedding vector(1536),
  attribute_embedding vector(1536),  -- attribute-name vector; fuzzy lookup only
  version int, idempotency_key text, created_at,
  raw_text text NULL, request_hash text NULL  -- untrusted input + replay fingerprint
)

relations(id, tenant_id, from_fact, to_fact, type)  -- supersedes|contradicts|depends_on|derived_from

decisions(id, tenant_id, fact_id, action, reason, method, model, created_at)  -- audit log
  -- action: replace|modify|coexist|reject|merge|historical|defer|accept
  -- method: rule|llm|human

fact_provenance(
  id, tenant_id, fact_id, contributing_fact_id NULL, source_id NULL,
  asserted_by, observed_at, method, confidence, created_at
)  -- append-only corroboration; contributing_fact_id points at a merged duplicate

conflicts(
  id, tenant_id, entity_id, attribute, incoming_fact_id, existing_fact_id NULL,
  status, reason, method, model, resolution NULL, resolved_by NULL,
  created_at, resolved_at NULL
)  -- open|resolved; unique per incoming fact

api_keys(id, tenant_id, name, key_prefix, key_hash, scopes text[], created_at, revoked_at, last_used_at)

usage_events(id, tenant_id, api_key_id, endpoint, ts)
```

## Indexes

- facts(tenant_id, entity_id, attribute, valid_from, valid_to)
- facts(tenant_id, idempotency_key) UNIQUE
- HNSW on facts.embedding and facts.attribute_embedding
- Partial index on `valid_to IS NULL` for current facts
- conflicts(tenant_id, status, created_at)
- fact_provenance(tenant_id, fact_id) and (tenant_id, contributing_fact_id)
- entities(tenant_id, name) for name-based history/query lookups
- usage_events(tenant_id, endpoint, ts) for `/v1/stats` aggregates

## Read path

Temporal reads use the half-open window:
`valid_from <= as_of AND (valid_to IS NULL OR valid_to > as_of)`.
Current reads use `status IN ('active','disputed') AND valid_to IS NULL` and may
be cached per `(tenant_id, entity_id)` in Redis. The cache entry carries a
`(count, sum(version))` signature validated against the facts table, and writes
and resolutions delete that key; no read-path query calls an LLM.

## Rules

No value updates, only close `valid_to` and insert. Provenance, decisions, and
relations are append-only (triggers reject UPDATE/DELETE). Migrations via Alembic
only. `attribute_embedding` is derived metadata and is the only additional fact
column the app role may update.
