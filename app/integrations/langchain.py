"""LangChain / LangGraph adapter.

The adapter is dependency-light: core store methods work with only the
MemoryMesh SDK. Tool and ``ToolNode`` helpers import ``langchain-core`` /
``langgraph`` lazily and raise an actionable error when those optional packages
are absent.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from memorymesh import AsyncClient, Client

_TOOL_INSTALL = (
    "LangChain tools require the optional 'langchain-core' package: "
    "pip install langchain-core"
)
_GRAPH_INSTALL = (
    "LangGraph ToolNode support requires the optional 'langgraph' package: "
    "pip install langgraph"
)


class MemoryMeshStore:
    """Synchronous store adapter for LangChain/LangGraph nodes."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        client: Client | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._owns_client = client is None
        self.client = client or Client(base_url, api_key, timeout=timeout)

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def __enter__(self) -> MemoryMeshStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def add(
        self,
        entity: str,
        attribute: str,
        value: Any,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self.client.add(entity, attribute, value, **kwargs)

    def query(
        self,
        entity: str,
        attribute: str | None = None,
        *,
        as_of: datetime | str | None = None,
        context: dict[str, Any] | None = None,
        entity_type: str | None = None,
    ) -> dict[str, Any]:
        return self.client.query(
            entity,
            attribute,
            as_of=as_of,
            context=context,
            entity_type=entity_type,
        )

    def as_of(
        self,
        entity: str,
        attribute: str | None = None,
        *,
        when: datetime | str | None = None,
        context: dict[str, Any] | None = None,
        entity_type: str | None = None,
    ) -> dict[str, Any]:
        return self.client.as_of(
            entity,
            attribute,
            when=when,
            context=context,
            entity_type=entity_type,
        )

    def history(self, entity: str, **kwargs: Any) -> dict[str, Any]:
        return self.client.history(entity, **kwargs)

    def explain(self, fact_id: str) -> dict[str, Any]:
        return self.client.explain(fact_id)


class AsyncMemoryMeshStore:
    """Asynchronous store adapter for LangGraph async nodes."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        client: AsyncClient | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._owns_client = client is None
        self.client = client or AsyncClient(base_url, api_key, timeout=timeout)

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()

    async def __aenter__(self) -> AsyncMemoryMeshStore:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def add(
        self,
        entity: str,
        attribute: str,
        value: Any,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return await self.client.add(entity, attribute, value, **kwargs)

    async def query(
        self,
        entity: str,
        attribute: str | None = None,
        *,
        as_of: datetime | str | None = None,
        context: dict[str, Any] | None = None,
        entity_type: str | None = None,
    ) -> dict[str, Any]:
        return await self.client.query(
            entity,
            attribute,
            as_of=as_of,
            context=context,
            entity_type=entity_type,
        )

    async def as_of(
        self,
        entity: str,
        attribute: str | None = None,
        *,
        when: datetime | str | None = None,
        context: dict[str, Any] | None = None,
        entity_type: str | None = None,
    ) -> dict[str, Any]:
        return await self.client.as_of(
            entity,
            attribute,
            when=when,
            context=context,
            entity_type=entity_type,
        )

    async def history(self, entity: str, **kwargs: Any) -> dict[str, Any]:
        return await self.client.history(entity, **kwargs)

    async def explain(self, fact_id: str) -> dict[str, Any]:
        return await self.client.explain(fact_id)


def langchain_tools(store: MemoryMeshStore) -> list[Any]:
    """Build LangChain ``StructuredTool`` objects bound to a store."""
    try:
        from langchain_core.tools import StructuredTool  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise ImportError(_TOOL_INSTALL) from exc

    def memory_add(
        entity: str,
        attribute: str,
        value: Any,
        context: dict[str, Any] | None = None,
        source: str | None = None,
        observed_at: str | None = None,
    ) -> dict[str, Any]:
        """Queue a fact for an entity and attribute."""
        return store.add(
            entity,
            attribute,
            value,
            context=context,
            source=source,
            observed_at=observed_at,
        )

    def memory_query(
        entity: str,
        attribute: str | None = None,
        as_of: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return current facts, or facts valid at an ISO-8601 instant."""
        return store.query(entity, attribute, as_of=as_of, context=context)

    def memory_history(entity: str) -> dict[str, Any]:
        """Return an entity's full fact timeline."""
        return store.history(entity)

    def memory_explain(fact_id: str) -> dict[str, Any]:
        """Explain a fact's decisions, provenance, and confidence."""
        return store.explain(fact_id)

    return [
        StructuredTool.from_function(func=memory_add, name="memory_add"),
        StructuredTool.from_function(func=memory_query, name="memory_query"),
        StructuredTool.from_function(func=memory_history, name="memory_history"),
        StructuredTool.from_function(func=memory_explain, name="memory_explain"),
    ]


def async_langchain_tools(store: AsyncMemoryMeshStore) -> list[Any]:
    """Build LangChain tools whose coroutines call an async store."""
    try:
        from langchain_core.tools import StructuredTool
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise ImportError(_TOOL_INSTALL) from exc

    async def memory_add(
        entity: str,
        attribute: str,
        value: Any,
        context: dict[str, Any] | None = None,
        source: str | None = None,
        observed_at: str | None = None,
    ) -> dict[str, Any]:
        """Queue a fact for an entity and attribute."""
        return await store.add(
            entity,
            attribute,
            value,
            context=context,
            source=source,
            observed_at=observed_at,
        )

    async def memory_query(
        entity: str,
        attribute: str | None = None,
        as_of: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return current facts, or facts valid at an ISO-8601 instant."""
        return await store.query(entity, attribute, as_of=as_of, context=context)

    async def memory_history(entity: str) -> dict[str, Any]:
        """Return an entity's full fact timeline."""
        return await store.history(entity)

    async def memory_explain(fact_id: str) -> dict[str, Any]:
        """Explain a fact's decisions, provenance, and confidence."""
        return await store.explain(fact_id)

    return [
        StructuredTool.from_function(
            coroutine=memory_add, name="memory_add", description=memory_add.__doc__
        ),
        StructuredTool.from_function(
            coroutine=memory_query, name="memory_query", description=memory_query.__doc__
        ),
        StructuredTool.from_function(
            coroutine=memory_history,
            name="memory_history",
            description=memory_history.__doc__,
        ),
        StructuredTool.from_function(
            coroutine=memory_explain,
            name="memory_explain",
            description=memory_explain.__doc__,
        ),
    ]


def memorymesh_tool_node(tools: list[Any]) -> Any:
    """Wrap tools in a LangGraph ``ToolNode`` (optional dependency)."""
    try:
        from langgraph.prebuilt import ToolNode  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise ImportError(_GRAPH_INSTALL) from exc
    return ToolNode(tools)
