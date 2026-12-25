"""The LangChain/LangGraph adapter is usable without hard dependencies."""

from __future__ import annotations

import importlib.util
from typing import Any

import pytest

from app.integrations.langchain import (
    MemoryMeshStore,
    langchain_tools,
    memorymesh_tool_node,
)


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def add(self, entity: str, attribute: str, value: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(
            ("add", {"entity": entity, "attribute": attribute, "value": value, **kwargs})
        )
        return {"fact_id": "f-1"}

    def query(self, entity: str, attribute: str | None = None, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("query", {"entity": entity, "attribute": attribute, **kwargs}))
        return {"facts": []}

    def as_of(
        self,
        entity: str,
        attribute: str | None = None,
        *,
        when: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self.query(entity, attribute, as_of=when, **kwargs)

    def history(self, entity: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("history", {"entity": entity, **kwargs}))
        return {"facts": []}

    def explain(self, fact_id: str) -> dict[str, Any]:
        self.calls.append(("explain", {"fact_id": fact_id}))
        return {"fact": {}}


def test_store_delegates_add_query_and_as_of() -> None:
    client = _FakeClient()
    store = MemoryMeshStore(client=client)  # type: ignore[arg-type]
    store.add("srv-1", "python_version", "3.12", context={"env": "prod"})
    store.query("srv-1", "python_version", as_of="2026-01-01T00:00:00+00:00")
    store.as_of("srv-1", "python_version", when="2025-01-01T00:00:00+00:00")
    store.history("srv-1")
    store.explain("fact-1")

    assert [call[0] for call in client.calls] == [
        "add",
        "query",
        "query",
        "history",
        "explain",
    ]
    assert client.calls[0][1]["context"] == {"env": "prod"}
    assert client.calls[2][1]["as_of"] == "2025-01-01T00:00:00+00:00"


def test_tool_helpers_report_optional_dependency_requirements() -> None:
    store = MemoryMeshStore(client=_FakeClient())  # type: ignore[arg-type]
    if importlib.util.find_spec("langchain_core") is None:
        with pytest.raises(ImportError, match="langchain-core"):
            langchain_tools(store)
    else:  # pragma: no cover - optional dependency installed in some environments
        tools = langchain_tools(store)
        assert {tool.name for tool in tools} == {
            "memory_add",
            "memory_query",
            "memory_history",
            "memory_explain",
        }

    if importlib.util.find_spec("langgraph") is None:
        with pytest.raises(ImportError, match="langgraph"):
            memorymesh_tool_node([])
