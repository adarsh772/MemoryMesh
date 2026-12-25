"""CI rule-enforcement checks for the non-negotiable architecture rules.

These are intentionally explicit so a failing CI job names the rule that broke:
- facts are append-only (no value UPDATE in application code);
- tenant isolation on every read endpoint;
- the read path never imports or calls an LLM/embedding component.
"""

from __future__ import annotations

import inspect
import re
import uuid
from pathlib import Path

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine

from app.api.routes import query as query_route
from app.core import retrieval
from app.core.config import Settings
from app.db.models import DECISION_ACTIONS
from helpers import auth_header, create_api_key, seed_tenant

APP_ROOT = Path(__file__).resolve().parents[1] / "app"


def test_application_code_never_updates_a_fact_value() -> None:
    offenders: list[str] = []
    for path in APP_ROOT.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if re.search(r"UPDATE\s+facts\s+SET\s+value", source, re.IGNORECASE):
            offenders.append(str(path))
        if re.search(r"\bfact\.value\s*=", source):
            offenders.append(str(path))
    assert offenders == [], f"append-only rule violated in: {offenders}"


def test_read_path_does_not_import_llm_or_embedding_components() -> None:
    forbidden = (
        "app.agents",
        "app.core.embedding",
        "httpx",
        "LLMExtractor",
        "LLMClassifier",
        "OpenAIEmbedder",
        "HashingEmbedder",
        ".post(",
    )
    for module in (query_route, retrieval):
        source = inspect.getsource(module)
        hits = [token for token in forbidden if token in source]
        assert hits == [], f"{module.__name__} read path imports/calls {hits}"


async def test_read_endpoints_are_tenant_isolated(
    client: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    test_settings: Settings,
) -> None:
    tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4()
    entity_a, fact_a = await seed_tenant(admin_engine, tenant_a, value="3.12")
    entity_b, fact_b = await seed_tenant(admin_engine, tenant_b, value="9.99")
    key_a, _, _ = await create_api_key(
        admin_engine,
        tenant_a,
        secret_key=test_settings.secret_key.get_secret_value(),
        scopes=["read"],
        name="ci-tenant-a",
    )
    headers = auth_header(key_a)

    # A tenant cannot resolve another tenant's entity by UUID or history.
    response = await client.get(
        "/v1/query", params={"entity": str(entity_b)}, headers=headers
    )
    assert response.status_code == 404
    response = await client.get(f"/v1/entities/{entity_b}/history", headers=headers)
    assert response.status_code == 404
    response = await client.get(f"/v1/facts/{fact_b}/explain", headers=headers)
    assert response.status_code == 404

    # Its own data remains visible, proving the test is not failing for auth.
    response = await client.get(
        "/v1/query", params={"entity": str(entity_a)}, headers=headers
    )
    assert response.status_code == 200
    assert [fact["value"] for fact in response.json()["facts"]] == [{"value": "3.12"}]
    assert all(fact["id"] != str(fact_b) for fact in response.json()["facts"])
    response = await client.get(f"/v1/facts/{fact_a}/explain", headers=headers)
    assert response.status_code == 200

    response = await client.get("/v1/conflicts", headers=headers)
    assert response.status_code == 200
    assert response.json()["total"] == 0


def test_every_audited_decision_action_is_known() -> None:
    assert set(DECISION_ACTIONS) == {
        "replace",
        "modify",
        "coexist",
        "reject",
        "merge",
        "historical",
        "defer",
        "accept",
    }
