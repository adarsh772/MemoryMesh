"""Python SDK for the MemoryMesh REST API.

The SDK is intentionally thin: it performs no local conflict resolution, no
caching, and no model calls. Every method maps to one REST request so SDK
clients observe exactly the server's tenant, audit, and rate-limit behavior.

``Client`` is synchronous; ``AsyncClient`` exposes the same surface for async
applications and agent runtimes.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx

DEFAULT_URL = "http://localhost:8000"
DEFAULT_TIMEOUT = 30.0


class MemoryMeshError(Exception):
    """A non-2xx response from MemoryMesh."""

    def __init__(self, status_code: int, detail: Any, retry_after: str | None = None) -> None:
        self.status_code = status_code
        self.detail = detail
        self.retry_after = retry_after
        super().__init__(f"MemoryMesh returned {status_code}: {detail}")


def _settings(
    base_url: str | None, api_key: str | None, timeout: float
) -> tuple[str, dict[str, str], float]:
    url = (base_url or os.environ.get("MEMORYMESH_URL") or DEFAULT_URL).rstrip("/")
    key = api_key or os.environ.get("MEMORYMESH_API_KEY")
    if not key:
        raise ValueError(
            "an API key is required (pass api_key=... or set MEMORYMESH_API_KEY)"
        )
    return url, {"Authorization": f"Bearer {key}"}, timeout


def _add_payload(
    *,
    entity: str,
    attribute: str,
    value: Any,
    entity_type: str,
    context: dict[str, Any] | None,
    source: str | None,
    asserted_by: str | None,
    observed_at: datetime | str | None,
    raw_text: str | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "entity": entity,
        "entity_type": entity_type,
        "attribute": attribute,
        "value": value,
    }
    if context is not None:
        payload["context"] = context
    if source is not None:
        payload["source"] = source
    if asserted_by is not None:
        payload["asserted_by"] = asserted_by
    if observed_at is not None:
        payload["observed_at"] = (
            observed_at.isoformat()
            if isinstance(observed_at, datetime)
            else observed_at
        )
    if raw_text is not None:
        payload["raw_text"] = raw_text
    return payload


def _query_params(
    *,
    entity: str,
    attribute: str | None,
    as_of: datetime | str | None,
    context: dict[str, Any] | None,
    entity_type: str | None,
) -> dict[str, str]:
    params = {"entity": entity}
    if attribute is not None:
        params["attribute"] = attribute
    if as_of is not None:
        params["as_of"] = as_of.isoformat() if isinstance(as_of, datetime) else as_of
    if context is not None:
        params["context"] = json.dumps(context, sort_keys=True, separators=(",", ":"))
    if entity_type is not None:
        params["entity_type"] = entity_type
    return params


def _result(response: httpx.Response) -> dict[str, Any]:
    if response.status_code >= 400:
        try:
            body = response.json()
        except ValueError:
            detail: Any = response.text
        else:
            detail = body.get("detail", body) if isinstance(body, dict) else body
        raise MemoryMeshError(
            response.status_code,
            detail,
            retry_after=response.headers.get("Retry-After"),
        )
    parsed = response.json()
    if not isinstance(parsed, dict):
        raise MemoryMeshError(response.status_code, "unexpected non-object response")
    return parsed


class Client:
    """Synchronous MemoryMesh client."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        url, headers, timeout = _settings(base_url, api_key, timeout)
        self._client = httpx.Client(base_url=url, headers=headers, timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def add(
        self,
        entity: str,
        attribute: str,
        value: Any,
        *,
        entity_type: str = "generic",
        context: dict[str, Any] | None = None,
        source: str | None = None,
        asserted_by: str | None = None,
        observed_at: datetime | str | None = None,
        raw_text: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        payload = _add_payload(
            entity=entity,
            attribute=attribute,
            value=value,
            entity_type=entity_type,
            context=context,
            source=source,
            asserted_by=asserted_by,
            observed_at=observed_at,
            raw_text=raw_text,
        )
        headers = {"Idempotency-Key": idempotency_key or uuid.uuid4().hex}
        return _result(self._client.post("/v1/facts", json=payload, headers=headers))

    def query(
        self,
        entity: str,
        attribute: str | None = None,
        *,
        as_of: datetime | str | None = None,
        context: dict[str, Any] | None = None,
        entity_type: str | None = None,
    ) -> dict[str, Any]:
        params = _query_params(
            entity=entity,
            attribute=attribute,
            as_of=as_of,
            context=context,
            entity_type=entity_type,
        )
        return _result(self._client.get("/v1/query", params=params))

    def as_of(
        self,
        entity: str,
        attribute: str | None = None,
        *,
        when: datetime | str | None = None,
        context: dict[str, Any] | None = None,
        entity_type: str | None = None,
    ) -> dict[str, Any]:
        return self.query(
            entity,
            attribute,
            as_of=when,
            context=context,
            entity_type=entity_type,
        )

    def history(
        self,
        entity: str,
        *,
        entity_type: str | None = None,
        attribute: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        if entity_type is not None:
            params["entity_type"] = entity_type
        if attribute is not None:
            params["attribute"] = attribute
        return _result(
            self._client.get(f"/v1/entities/{quote(str(entity), safe='')}/history", params=params)
        )

    def explain(self, fact_id: str | uuid.UUID) -> dict[str, Any]:
        return _result(self._client.get(f"/v1/facts/{quote(str(fact_id), safe='')}/explain"))

    def stats(self, *, days: int = 30) -> dict[str, Any]:
        return _result(self._client.get("/v1/stats", params={"days": days}))

    def conflicts(
        self,
        *,
        status: str = "open",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        return _result(
            self._client.get(
                "/v1/conflicts",
                params={"status": status, "limit": limit, "offset": offset},
            )
        )

    def resolve(
        self, conflict_id: str | uuid.UUID, action: str, reason: str
    ) -> dict[str, Any]:
        return _result(
            self._client.post(
                f"/v1/conflicts/{quote(str(conflict_id), safe='')}/resolve",
                json={"action": action, "reason": reason},
            )
        )


class AsyncClient:
    """Asynchronous MemoryMesh client with the same surface as ``Client``."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        url, headers, timeout = _settings(base_url, api_key, timeout)
        self._client = httpx.AsyncClient(base_url=url, headers=headers, timeout=timeout)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> AsyncClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def add(
        self,
        entity: str,
        attribute: str,
        value: Any,
        *,
        entity_type: str = "generic",
        context: dict[str, Any] | None = None,
        source: str | None = None,
        asserted_by: str | None = None,
        observed_at: datetime | str | None = None,
        raw_text: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        payload = _add_payload(
            entity=entity,
            attribute=attribute,
            value=value,
            entity_type=entity_type,
            context=context,
            source=source,
            asserted_by=asserted_by,
            observed_at=observed_at,
            raw_text=raw_text,
        )
        headers = {"Idempotency-Key": idempotency_key or uuid.uuid4().hex}
        return _result(await self._client.post("/v1/facts", json=payload, headers=headers))

    async def query(
        self,
        entity: str,
        attribute: str | None = None,
        *,
        as_of: datetime | str | None = None,
        context: dict[str, Any] | None = None,
        entity_type: str | None = None,
    ) -> dict[str, Any]:
        params = _query_params(
            entity=entity,
            attribute=attribute,
            as_of=as_of,
            context=context,
            entity_type=entity_type,
        )
        return _result(await self._client.get("/v1/query", params=params))

    async def as_of(
        self,
        entity: str,
        attribute: str | None = None,
        *,
        when: datetime | str | None = None,
        context: dict[str, Any] | None = None,
        entity_type: str | None = None,
    ) -> dict[str, Any]:
        return await self.query(
            entity,
            attribute,
            as_of=when,
            context=context,
            entity_type=entity_type,
        )

    async def history(
        self,
        entity: str,
        *,
        entity_type: str | None = None,
        attribute: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str] = {}
        if entity_type is not None:
            params["entity_type"] = entity_type
        if attribute is not None:
            params["attribute"] = attribute
        return _result(
            await self._client.get(
                f"/v1/entities/{quote(str(entity), safe='')}/history", params=params
            )
        )

    async def explain(self, fact_id: str | uuid.UUID) -> dict[str, Any]:
        return _result(
            await self._client.get(f"/v1/facts/{quote(str(fact_id), safe='')}/explain")
        )

    async def stats(self, *, days: int = 30) -> dict[str, Any]:
        return _result(await self._client.get("/v1/stats", params={"days": days}))

    async def conflicts(
        self,
        *,
        status: str = "open",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        return _result(
            await self._client.get(
                "/v1/conflicts",
                params={"status": status, "limit": limit, "offset": offset},
            )
        )

    async def resolve(
        self, conflict_id: str | uuid.UUID, action: str, reason: str
    ) -> dict[str, Any]:
        return _result(
            await self._client.post(
                f"/v1/conflicts/{quote(str(conflict_id), safe='')}/resolve",
                json={"action": action, "reason": reason},
            )
        )
