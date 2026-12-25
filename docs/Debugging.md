# Debugging

| Symptom                 | Check                                                                 |
| ----------------------- | --------------------------------------------------------------------- |
| Fact stuck in `pending` | Worker running? Redis stream lag metric; dead-letter stream           |
| Wrong fact returned     | `GET /facts/{id}/explain`; check validity windows and as_of           |
| Duplicate facts         | Idempotency key missing; unique index on (tenant_id, idempotency_key) |
| Stale answers           | Cache invalidation after resolve; TTL on Redis keys                   |
| Slow reads              | EXPLAIN the query; missing partial index on `valid_to IS NULL`        |
| LLM cost spike          | Cache hit rate; ambiguous-case ratio; per-tenant budget               |
| Cross-tenant data       | RLS policy; missing tenant_id filter                                  |

## Tools

Trace by `request_id` / `fact_id` in logs. Use OpenTelemetry traces across API, queue, and worker.
Never paste fact contents into logs while debugging production.
