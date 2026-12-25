# Testing & QA

## Unit

`tests/test_rules.py` covers every deterministic branch: accept, low-trust
reject, fuzzy defer, context coexist, duplicate merge, newer/equal or higher
trust replace, newer/lower trust ambiguity, older historical, timestamp ties,
context aliases, and candidate selection.

`tests/test_scoring.py` covers recency half-life, corroboration, weight
application, clamping, and rounding.

`tests/test_classifier.py` covers strict JSON, fenced JSON, rejected `modify`
output, invalid JSON, HTTP errors, transport errors, fact-pair caching, daily
budget exhaustion, and prompt fencing: untrusted content stays inside
`<untrusted_data>`, is absent from the system role, and cannot change the output
schema.

## Integration

Full add-to-resolution flow with Postgres + Redis. Tests provision an embedded
Postgres 16 + pgvector (`pgserver`) and use `fakeredis`, so no Docker is
required; set `TEST_DATABASE_URL` to run against an external database.
`tests/test_candidates.py` verifies exact matching excludes history, pending,
and other tenants; fuzzy attribute matching returns only when exact is empty.
`tests/test_contradictions.py` verifies:

- Python 3.10 -> 3.12 replacement closes `valid_to`, writes `supersedes`, and
  explains the decision;
- duplicate values merge provenance and raise confidence;
- older observations are retained as historical;
- a low-trust rumor is rejected while the trusted fact stays active;
- staging and production coexist;
- fuzzy attributes open a review item, and a human override is applied and
  audited;
- ambiguous pairs use the classifier, while low confidence or a missing
  classifier defers;
- source reliability changes confidence;
- tenant isolation on `GET /v1/conflicts`.

Every decision has a non-empty `reason` and a `method` (`rule`, `llm`, or
`human`), so the audit table explains every fact state.

`tests/test_query.py` verifies points in time before and after a replacement,
context subset filters, the second read hitting the Redis cache, cache
invalidation after a replacement, and a no-LLM gate: LLM/embedding entry points
and HTTP POSTs raise if the read path invokes them.

`tests/test_history_explain.py` verifies history by name and UUID, decision and
relation directions, provenance/source/confidence explanations, and tenant
isolation. `tests/test_stats.py` verifies DAU, active keys, facts added, queries,
and conflict resolutions from `usage_events`. `tests/test_rate_limit.py` verifies
per-key isolation, `429`, and `Retry-After`.

`tests/test_sdk_mcp.py` starts a real local uvicorn server and an MCP subprocess.
It adds two conflicting facts (one through `memorymesh.Client`, one through
MCP), queries now and as-of the past through both, and exercises history/explain
end to end. `tests/test_langchain_adapter.py` covers the adapter without
requiring the optional LangChain/LangGraph packages.

## Chaos

Kill a worker mid-write: no loss, no duplicates (idempotency + dead-letter retry).
Covered by an integration test that abandons a message in the consumer group's
pending list and asserts a second worker reclaims and activates it exactly once.

## Correctness benchmark

Labeled dataset of conflicting facts. Report accuracy per class (replace/modify/
coexist/reject). Fail CI if accuracy drops below the threshold. Not yet
implemented.

## Concurrency

`tests/test_concurrency.py` resolves five conflicting facts for one entity both
serially and concurrently (two workers). Final statuses must match exactly: one
current `active` fact and all older values `historical`. The resolver's
`pg_advisory_xact_lock` serializes the decisions.

## Load (k6)

Targets: p95 read < 50 ms at 1,000 req/s; sustained write throughput with no lost facts.

## Demo script

Python 3.10 -> 3.12 migration, a rumor from a low-trust source, staging vs prod
coexistence. These are executable in `tests/test_contradictions.py`.
