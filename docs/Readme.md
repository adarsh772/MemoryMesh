# MemoryMesh

Conflict-aware long-term memory for AI agents. Facts change; your agent should know which is current,
which is historical, and why.

## Quickstart

```bash
docker compose up -d
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
uv run python -m app.worker
```

```python
from memorymesh import Client

with Client("http://localhost:8000", "mm_...") as client:
    client.add("server-a", "python_version", "3.10")
    client.add("server-a", "python_version", "3.12")
    print(client.query("server-a", "python_version"))       # current: 3.12
    print(client.history("server-a"))                       # 3.10 is historical
```

The same tools are available to agents through `python -m app.mcp` and the
LangChain/LangGraph adapter in `app/integrations/langchain.py`.

## Docs

See the files in /docs. Contributing: see AGENTS.md and Feature Development.
License: Apache-2.0
