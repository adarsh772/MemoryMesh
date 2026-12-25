"""Extractor interface, deterministic fake, and factory."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from app.core.config import Settings


class ExtractionError(RuntimeError):
    """The extractor could not produce a well-formed fact."""


@dataclass(frozen=True, slots=True)
class SourceFact:
    """A submitted fact plus untrusted raw input (never logged)."""

    entity: str
    attribute: str
    value: Any
    context: dict[str, Any]
    observed_at: datetime
    confidence: float
    raw_text: str | None = None


@dataclass(frozen=True, slots=True)
class ExtractedFact:
    entity: str
    attribute: str
    value: Any
    context: dict[str, Any]
    observed_at: datetime
    confidence: float


class Extractor(Protocol):
    name: str
    method: str
    model: str | None

    async def extract(self, fact: SourceFact) -> ExtractedFact: ...


class FakeExtractor:
    """Deterministic pass-through used in tests and default local runs."""

    name = "fake"
    method = "rule"
    model: str | None = None

    async def extract(self, fact: SourceFact) -> ExtractedFact:
        return ExtractedFact(
            entity=fact.entity,
            attribute=fact.attribute,
            value=fact.value,
            context=fact.context,
            observed_at=fact.observed_at,
            confidence=fact.confidence,
        )


def build_extractor(settings: Settings) -> Extractor:
    if settings.extractor == "llm":
        if settings.llm_api_key is None:
            raise RuntimeError("LLM_API_KEY is required when EXTRACTOR=llm")
        from app.agents.llm_extractor import LLMExtractor

        return LLMExtractor(
            api_key=settings.llm_api_key.get_secret_value(),
            base_url=settings.llm_base_url,
            model=settings.llm_model,
            timeout_seconds=settings.llm_timeout_seconds,
            input_cost_per_million=settings.llm_input_cost_per_million,
            output_cost_per_million=settings.llm_output_cost_per_million,
        )
    return FakeExtractor()
