"""MemoryMesh MCP server.

This is a deliberately thin MCP (JSON-RPC over stdio) façade over the REST API:
it uses the Python SDK, sends the configured API key, and never touches the
database directly. The API therefore enforces auth, tenancy, audit, and rate
limits exactly as it does for any other client.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from typing import Any

from memorymesh import AsyncClient, MemoryMeshError

from app import __version__

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "memorymesh"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "memory_add",
        "description": (
            "Queue a fact for an entity and attribute. The write is asynchronous; "
            "use memory_query after the worker has processed it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "entity": {"type": "string"},
                "entity_type": {"type": "string", "default": "generic"},
                "attribute": {"type": "string"},
                "value": {},
                "context": {"type": "object", "additionalProperties": True},
                "source": {"type": "string"},
                "asserted_by": {"type": "string"},
                "observed_at": {"type": "string", "format": "date-time"},
                "raw_text": {"type": "string"},
                "idempotency_key": {"type": "string"},
            },
            "required": ["entity", "attribute", "value"],
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_query",
        "description": (
            "Return current facts, or facts whose validity window contains as_of. "
            "context is a JSON object filter (subset match)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "entity": {"type": "string"},
                "attribute": {"type": "string"},
                "as_of": {"type": "string", "format": "date-time"},
                "context": {"type": "object", "additionalProperties": True},
                "entity_type": {"type": "string"},
            },
            "required": ["entity"],
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_history",
        "description": "Return an entity's full fact timeline with decisions and relations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entity": {"type": "string"},
                "entity_type": {"type": "string"},
                "attribute": {"type": "string"},
            },
            "required": ["entity"],
            "additionalProperties": False,
        },
    },
    {
        "name": "memory_explain",
        "description": (
            "Explain one fact: audit decisions, provenance, relations, source, and "
            "confidence components."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"fact_id": {"type": "string"}},
            "required": ["fact_id"],
            "additionalProperties": False,
        },
    },
]


def _tool_result(payload: Any, *, is_error: bool = False) -> dict[str, Any]:
    text = (
        payload
        if isinstance(payload, str)
        else json.dumps(payload, indent=2, sort_keys=True, default=str)
    )
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


async def _call_tool(client: AsyncClient, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    try:
        if name == "memory_add":
            result = await client.add(
                str(arguments["entity"]),
                str(arguments["attribute"]),
                arguments["value"],
                entity_type=str(arguments.get("entity_type", "generic")),
                context=arguments.get("context"),
                source=arguments.get("source"),
                asserted_by=arguments.get("asserted_by"),
                observed_at=arguments.get("observed_at"),
                raw_text=arguments.get("raw_text"),
                idempotency_key=arguments.get("idempotency_key"),
            )
        elif name == "memory_query":
            result = await client.query(
                str(arguments["entity"]),
                arguments.get("attribute"),
                as_of=arguments.get("as_of"),
                context=arguments.get("context"),
                entity_type=arguments.get("entity_type"),
            )
        elif name == "memory_history":
            result = await client.history(
                str(arguments["entity"]),
                entity_type=arguments.get("entity_type"),
                attribute=arguments.get("attribute"),
            )
        elif name == "memory_explain":
            result = await client.explain(str(arguments["fact_id"]))
        else:
            return _tool_result(f"unknown tool: {name}", is_error=True)
    except MemoryMeshError as exc:
        message = f"MemoryMesh error {exc.status_code}: {exc.detail}"
        if exc.retry_after is not None:
            message = f"{message} (retry after {exc.retry_after}s)"
        return _tool_result(message, is_error=True)
    except (KeyError, TypeError, ValueError) as exc:
        return _tool_result(f"invalid arguments: {type(exc).__name__}", is_error=True)
    return _tool_result(result)


async def handle(
    client: AsyncClient, message: Any
) -> dict[str, Any] | None:
    """Handle one JSON-RPC message. Notifications return ``None``."""
    has_id = isinstance(message, dict) and "id" in message
    request_id = message.get("id") if isinstance(message, dict) else None
    if not isinstance(message, dict) or not isinstance(message.get("method"), str):
        if not has_id:
            return None
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32600, "message": "invalid request"},
        }

    method = message["method"]
    params = message.get("params") or {}

    if method.startswith("notifications/"):
        return None
    if method == "initialize":
        result: dict[str, Any] = {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": __version__},
            "instructions": (
                "MemoryMesh resolves conflicting facts and preserves history. "
                "Writes are asynchronous; query after the engine has processed them."
            ),
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        if not isinstance(params, dict):
            if not has_id:
                return None
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32602, "message": "invalid params"},
            }
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(tool_name, str) or not isinstance(arguments, dict):
            if not has_id:
                return None
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32602, "message": "invalid params"},
            }
        result = await _call_tool(client, tool_name, arguments)
    else:
        if not has_id:
            return None
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32601, "message": "method not found"},
        }

    if not has_id:
        return None
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _write(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
    sys.stdout.flush()


async def serve(client: AsyncClient) -> None:
    while True:
        line = await asyncio.to_thread(sys.stdin.readline)
        if not line:
            break
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            _write(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "parse error"},
                }
            )
            continue
        try:
            response = await handle(client, message)
        except Exception as exc:  # protocol loop must survive a bad request
            print(f"memorymesh mcp internal error: {type(exc).__name__}", file=sys.stderr)
            if isinstance(message, dict) and "id" in message:
                response = {
                    "jsonrpc": "2.0",
                    "id": message.get("id"),
                    "error": {"code": -32603, "message": "internal error"},
                }
            else:
                response = None
        if response is not None:
            _write(response)


def _args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MemoryMesh MCP stdio server")
    parser.add_argument("--url", default=os.environ.get("MEMORYMESH_URL"))
    parser.add_argument("--api-key", default=os.environ.get("MEMORYMESH_API_KEY"))
    parser.add_argument(
        "--timeout",
        type=float,
        default=float(os.environ.get("MEMORYMESH_TIMEOUT_SECONDS", "30")),
    )
    return parser.parse_args()


async def main() -> None:
    args = _args()
    api_key = args.api_key or os.environ.get("MEMORYMESH_API_KEY")
    if not api_key:
        print("MEMORYMESH_API_KEY is required", file=sys.stderr)
        raise SystemExit(2)
    async with AsyncClient(args.url, api_key, timeout=args.timeout) as client:
        await serve(client)


def run() -> None:
    asyncio.run(main())


if __name__ == "__main__":  # pragma: no cover - exercised by subprocess tests
    run()
