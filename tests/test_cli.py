"""The out-of-band API-key bootstrap used by docker compose."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx

from app.cli import main as cli_main
from app.core.config import Settings


async def test_create_key_cli_writes_json_and_key_authenticates(
    client: httpx.AsyncClient,
    test_settings: Settings,
    monkeypatch: object,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr("app.cli.get_settings", lambda: test_settings)  # type: ignore[attr-defined]
    output = tmp_path / "api_key.json"
    code = await asyncio.to_thread(
        cli_main,
        [
            "create-key",
            "--name",
            "bootstrap",
            "--scopes",
            "read,write,admin",
            "--output",
            str(output),
        ],
    )
    assert code == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["name"] == "bootstrap"
    assert payload["scopes"] == ["read", "write", "admin"]
    assert payload["api_key"].startswith("mm_")

    response = await client.get(
        "/v1/whoami",
        headers={"Authorization": f"Bearer {payload['api_key']}"},
    )
    assert response.status_code == 200
    assert response.json()["tenant_id"] == payload["tenant_id"]
