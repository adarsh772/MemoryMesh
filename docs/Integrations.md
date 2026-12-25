# Integrations

- **Python SDK:** `from memorymesh import Client, AsyncClient`. Methods: `add`,
  `query`, `as_of`, `history`, `explain`, `stats`, `conflicts`, `resolve`.
  `Client` is synchronous; `AsyncClient` mirrors it for async runtimes.
- **MCP:** `python -m app.mcp` exposes `memory_add`, `memory_query`,
  `memory_history`, and `memory_explain` over stdio. It is a thin client of the
  REST API and inherits auth and rate limits. See `docs/MCP Connection.md`.
- **LangChain / LangGraph:** `app.integrations.langchain.MemoryMeshStore`
  provides `add`, `query`, `as_of`, `history`, and `explain`. The optional
  `langchain_tools` / `async_langchain_tools` helpers and
  `memorymesh_tool_node` import `langchain-core` / `langgraph` lazily.
- **Webhooks:** notify on `conflict.opened`, `fact.replaced`, `fact.rejected`.
- **Ingest connectors (later):** GitHub/deploy logs, CMDB, CRM, Slack.
- **Observability:** Prometheus scrape endpoint, OTLP exporter.
- **Analytics:** self-hosted Umami for site visits; opt-in anonymous telemetry for installs.

Every connector must pass through the same ingestion API (no side doors). The
SDK, MCP server, and adapters never read the database directly.
