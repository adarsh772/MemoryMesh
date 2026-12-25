# Implementation Plan

Build in this order. Each phase ends with passing tests.

1. Data model + migrations (tenant_id, versions, validity windows)
2. Ingestion API + queue (idempotent, 202 response)
3. Rule engine (deterministic conflict handling)
4. Temporal retrieval + Redis cache
5. LLM classifier for ambiguous cases + audit log
6. Provenance + confidence scoring
7. Review queue + resolve endpoints
8. SDK + MCP server + LangChain/LangGraph adapters
9. Admin UI (graph, timeline, review, stats)
10. Load tests, benchmark, chaos tests, docs, Docker/Helm

## Definition of done (per phase)

Tests pass, lint/types clean, docs updated, migration included, metrics added.
