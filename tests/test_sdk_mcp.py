"""End-to-end SDK + MCP demo against a real local HTTP server."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import uvicorn
from memorymesh import Client
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.extractor import FakeExtractor
from app.core.config import Settings
from app.integrations.langchain import MemoryMeshStore
from app.main import create_app
from app.worker.worker import FactWorker
from helpers import ROOT, create_api_key

T0 = datetime.now(UTC) - timedelta(hours=3)
T1 = datetime.now(UTC) - timedelta(hours=2)


def _worker(app: object, settings: Settings) -> FactWorker:
    return FactWorker(
        settings=settings,
        session_factory=app.state.session_factory,  # type: ignore[attr-defined]
        queue=app.state.queue,  # type: ignore[attr-defined]
        extractor=FakeExtractor(),
        consumer_name=f"integration-{uuid.uuid4().hex[:6]}",
        shards=[0, 1, 2, 3],
    )


async def _drain(worker: FactWorker) -> None:
    for _ in range(100):
        if await worker.process_once() == 0:
            return
    raise AssertionError("worker did not drain")


async def _start_server(app: object) -> tuple[uvicorn.Server, asyncio.Task[None], int]:
    config = uvicorn.Config(
        app,  # type: ignore[arg-type]
        host="127.0.0.1",
        port=0,
        log_level="error",
        access_log=False,
        lifespan="on",
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    for _ in range(500):
        if server.started:
            break
        if task.done():
            await task
            raise AssertionError("uvicorn exited before startup")
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("uvicorn did not start")
    port = server.servers[0].sockets[0].getsockname()[1]  # type: ignore[union-attr]
    return server, task, int(port)


async def _rpc(proc: asyncio.subprocess.Process, payload: dict[str, Any]) -> dict[str, Any]:
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
    await proc.stdin.drain()
    line = await asyncio.wait_for(proc.stdout.readline(), timeout=20)
    assert line, "MCP server closed stdout"
    return json.loads(line)


async def _notify(proc: asyncio.subprocess.Process, payload: dict[str, Any]) -> None:
    assert proc.stdin is not None
    proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
    await proc.stdin.drain()


def _tool_payload(response: dict[str, Any]) -> dict[str, Any]:
    result = response["result"]
    assert result["isError"] is False, result
    return json.loads(result["content"][0]["text"])


async def test_full_demo_through_sdk_and_mcp(
    test_settings: Settings,
    fake_redis: object,
    admin_engine: AsyncEngine,
) -> None:
    tenant = uuid.uuid4()
    api_key, _, _ = await create_api_key(
        admin_engine,
        tenant,
        secret_key=test_settings.secret_key.get_secret_value(),
        scopes=["read", "write"],
    )
    application = create_app(test_settings, redis_client=fake_redis)  # type: ignore[arg-type]
    worker = _worker(application, test_settings)
    await worker.start()
    server, server_task, port = await _start_server(application)
    base_url = f"http://127.0.0.1:{port}"

    env = os.environ.copy()
    env["MEMORYMESH_URL"] = base_url
    env["MEMORYMESH_API_KEY"] = api_key
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    mcp = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.mcp",
        cwd=str(ROOT),
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )

    try:
        initialized = await _rpc(
            mcp,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1"},
                },
            },
        )
        assert initialized["result"]["serverInfo"]["name"] == "memorymesh"
        await _notify(
            mcp,
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        listed = await _rpc(mcp, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = {tool["name"] for tool in listed["result"]["tools"]}
        assert names == {
            "memory_add",
            "memory_query",
            "memory_history",
            "memory_explain",
        }

        # First fact through the synchronous Python SDK.
        def sdk_add() -> dict[str, Any]:
            with Client(base_url, api_key) as sdk:
                return sdk.add(
                    "demo-srv",
                    "python_version",
                    "3.10",
                    entity_type="server",
                    source="sdk",
                    observed_at=T0,
                )

        first = await asyncio.to_thread(sdk_add)
        assert first["status"] == "pending"
        await _drain(worker)

        # Second, conflicting fact through MCP.
        added = await _rpc(
            mcp,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "memory_add",
                    "arguments": {
                        "entity": "demo-srv",
                        "entity_type": "server",
                        "attribute": "python_version",
                        "value": "3.12",
                        "source": "mcp",
                        "observed_at": T1.isoformat(),
                    },
                },
            },
        )
        added_payload = _tool_payload(added)
        assert added_payload["status"] == "pending"
        await _drain(worker)

        past_iso = (T0 + timedelta(minutes=10)).isoformat()

        def sdk_reads() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
            with Client(base_url, api_key) as sdk:
                store = MemoryMeshStore(client=sdk)
                now = sdk.query("demo-srv", "python_version")
                past = store.as_of("demo-srv", "python_version", when=past_iso)
                history = sdk.history("demo-srv")
                explain = sdk.explain(str(added_payload["fact_id"]))
                return now, past, history, explain

        now, past, history, explain = await asyncio.to_thread(sdk_reads)
        assert [fact["value"] for fact in now["facts"]] == ["3.12"]
        assert [fact["value"] for fact in past["facts"]] == ["3.10"]
        assert history["total"] == 2
        assert explain["fact"]["status"] == "active"
        assert explain["decisions"][0]["action"] == "replace"

        mcp_now = _tool_payload(
            await _rpc(
                mcp,
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "memory_query",
                        "arguments": {
                            "entity": "demo-srv",
                            "attribute": "python_version",
                        },
                    },
                },
            )
        )
        assert [fact["value"] for fact in mcp_now["facts"]] == ["3.12"]

        mcp_past = _tool_payload(
            await _rpc(
                mcp,
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "memory_query",
                        "arguments": {
                            "entity": "demo-srv",
                            "attribute": "python_version",
                            "as_of": past_iso,
                        },
                    },
                },
            )
        )
        assert [fact["value"] for fact in mcp_past["facts"]] == ["3.10"]

        mcp_history = _tool_payload(
            await _rpc(
                mcp,
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {
                        "name": "memory_history",
                        "arguments": {"entity": "demo-srv"},
                    },
                },
            )
        )
        assert mcp_history["total"] == 2

        mcp_explain = _tool_payload(
            await _rpc(
                mcp,
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {
                        "name": "memory_explain",
                        "arguments": {"fact_id": added_payload["fact_id"]},
                    },
                },
            )
        )
        assert mcp_explain["fact"]["status"] == "active"
    finally:
        await worker.stop()
        await worker.aclose()
        if mcp.returncode is None:
            mcp.terminate()
            try:
                await asyncio.wait_for(mcp.wait(), timeout=10)
            except TimeoutError:
                mcp.kill()
                await mcp.wait()
        server.should_exit = True
        await asyncio.wait_for(server_task, timeout=15)
