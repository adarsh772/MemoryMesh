"""Attribute embeddings for fuzzy candidate matching.

Only the attribute name is embedded. Fact values are never sent to an embedding
provider here. ``hashing`` is deterministic and dependency-free; ``openai``
uses the configured OpenAI-compatible embeddings endpoint.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
from typing import Any, Protocol

import httpx

from app.core.config import Settings
from app.core.metrics import record_llm_call, record_llm_usage

logger = logging.getLogger(__name__)

_TOKEN = re.compile(r"[a-z0-9]+")
_DIMENSIONS = 1536


class EmbeddingError(RuntimeError):
    pass


class Embedder(Protocol):
    name: str

    async def embed(self, text: str) -> list[float]: ...


def _normalize_text(text: str) -> str:
    return re.sub(r"[_\-./]+", " ", text.lower()).strip()


class HashingEmbedder:
    """Deterministic feature hashing (local/test default).

    Normalization makes ``python_version`` and ``python version`` identical,
    which is exactly the kind of attribute drift fuzzy matching must catch.
    """

    name = "hashing"
    model: str | None = None

    def __init__(self, dimensions: int = _DIMENSIONS) -> None:
        self.dimensions = dimensions

    async def embed(self, text: str) -> list[float]:
        tokens = _TOKEN.findall(_normalize_text(text)) or ["_"]
        vector = [0.0] * self.dimensions
        for token in tokens:
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimensions
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(component * component for component in vector))
        if norm == 0:
            vector[0] = 1.0
            return vector
        return [component / norm for component in vector]


class OpenAIEmbedder:
    name = "openai"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        timeout_seconds: float = 10.0,
        input_cost_per_million: float = 0.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self.model = model
        self._timeout = timeout_seconds
        self._input_cost = input_cost_per_million
        self._client = client
        self._owns_client = client is None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout)
        return self._client

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()

    async def embed(self, text: str) -> list[float]:
        client = await self._get_client()
        try:
            response = await client.post(
                f"{self._base_url}/embeddings",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={"model": self.model, "input": _normalize_text(text)},
            )
        except httpx.HTTPError as exc:
            record_llm_call(kind="embedding", model=self.model, status="transport_error")
            raise EmbeddingError(
                f"embedding transport failure: {type(exc).__name__}"
            ) from None
        record_llm_call(kind="embedding", model=self.model, status=str(response.status_code))
        if response.status_code >= 400:
            logger.warning(
                "embedding_http_error",
                extra={
                    "event": "embedding_http_error",
                    "http_status": response.status_code,
                },
            )
            raise EmbeddingError(f"embedding endpoint returned {response.status_code}")
        try:
            payload: Any = response.json()
            record_llm_usage(
                kind="embedding",
                model=self.model,
                body=payload,
                input_cost_per_million=self._input_cost,
            )
            embedding = payload["data"][0]["embedding"]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise EmbeddingError(
                f"invalid embedding response: {type(exc).__name__}"
            ) from None
        if not isinstance(embedding, list) or len(embedding) != _DIMENSIONS:
            raise EmbeddingError("embedding response has the wrong dimensions")
        return [float(component) for component in embedding]


def build_embedder(settings: Settings) -> Embedder:
    if settings.embedder == "openai":
        if settings.llm_api_key is None:
            raise RuntimeError("LLM_API_KEY is required when EMBEDDER=openai")
        return OpenAIEmbedder(
            api_key=settings.llm_api_key.get_secret_value(),
            base_url=settings.llm_base_url,
            model=settings.embedding_model,
            timeout_seconds=settings.embedding_timeout_seconds,
            input_cost_per_million=settings.embedding_input_cost_per_million,
        )
    return HashingEmbedder()
