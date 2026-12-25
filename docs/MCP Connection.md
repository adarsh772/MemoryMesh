# MCP Connection

MemoryMesh exposes an MCP server (`app/mcp`) so any MCP-capable agent can use it.
The server speaks JSON-RPC over stdio and is a thin client of the REST API: no
direct database access, same API key, same tenant scope, same rate limits.

## Tools

- `memory_add(entity, attribute, value, source?, context?, observed_at?, ...)`
- `memory_query(entity, attribute?, as_of?, context?, entity_type?)`
- `memory_history(entity, entity_type?, attribute?)`
- `memory_explain(fact_id)`

Writes are asynchronous. After `memory_add` returns `pending`, the worker must
process the fact before `memory_query` shows it. Use `memory_query` with
`as_of` to read a point in time after a replacement.

## Connect (example client config)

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

Optional: `MEMORYMESH_TIMEOUT_SECONDS` (default 30), or `--url`, `--api-key`,
and `--timeout` flags. Missing `MEMORYMESH_API_KEY` exits with status 2 and a
message on stderr; stdout is reserved for protocol messages.

## Rules

The MCP server never logs fact contents. Errors are returned as tool results
with `isError: true`; a non-2xx REST response becomes a tool error rather than a
protocol failure.
