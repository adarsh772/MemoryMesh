"""Application configuration, loaded from environment variables (and .env)."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_SECRET = "change-me-to-a-long-random-string"


class Settings(BaseSettings):
    """Runtime configuration.

    Values come from process environment variables first, then ``.env``.
    Names are case-insensitive (``DATABASE_URL`` -> ``database_url``).
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "MemoryMesh"
    environment: Literal["local", "test", "staging", "production"] = "local"
    log_level: str = "INFO"
    log_format: Literal["json", "console"] = "json"

    database_url: str = "postgresql+asyncpg://memorymesh:memorymesh@localhost:5432/memorymesh"
    # Every request transaction downgrades to this non-superuser role so that
    # row-level security applies even when the connecting role is a superuser.
    # Set to "" when the connecting role already is the least-privilege app role.
    db_app_role: str = "memorymesh_app"
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_pool_recycle_seconds: int = 1800

    redis_url: str = "redis://localhost:6379/0"
    readiness_timeout_seconds: float = 2.0

    # Read path
    query_cache_ttl_seconds: int = 30
    # Usage rows are batched off the request path so reads never wait for an
    # accounting commit. A crash can lose the final flush window.
    usage_flush_interval_seconds: float = 0.5
    usage_max_buffer: int = 20000

    # Observability. Tracing is opt-in so local/test processes do not export.
    metrics_enabled: bool = True
    admin_dist_path: str = "admin/dist"
    worker_metrics_bind: str = "0.0.0.0"
    worker_metrics_port: int = 9101
    metrics_refresh_seconds: float = 5.0
    otel_enabled: bool = False
    otel_service_name: str = "memorymesh-api"
    otel_exporter_otlp_endpoint: str = "http://localhost:4318/v1/traces"
    # Comma-separated key=value pairs, e.g. "authorization=Bearer token".
    otel_exporter_headers: str = ""
    otel_sample_ratio: float = 1.0

    # Per-API-key rate limit. Set requests to 0 to disable.
    rate_limit_requests: int = 600
    rate_limit_window_seconds: int = 60
    rate_limit_prefix: str = "memorymesh:ratelimit"

    # Write path / queue
    queue_stream_prefix: str = "memorymesh:facts"
    queue_group: str = "workers"
    queue_shard_count: int = 8
    queue_claim_min_idle_ms: int = 60000
    queue_shard_lease_ms: int = 30000
    queue_recover_interval_seconds: float = 5.0
    worker_poll_seconds: float = 0.2
    retry_base_seconds: float = 2.0
    retry_max_seconds: float = 300.0
    retry_max_attempts: int = 5

    # Extractor / classifier / embeddings
    extractor: Literal["fake", "llm"] = "fake"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = 20.0
    # USD per million tokens, used only for the cost meter.
    llm_input_cost_per_million: float = 0.15
    llm_output_cost_per_million: float = 0.60
    embedding_input_cost_per_million: float = 0.02

    # Contradiction engine
    low_reliability_threshold: float = 0.2
    default_source_reliability: float = 0.5
    recency_half_life_days: float = 180.0
    fuzzy_attribute_threshold: float = 0.82
    fuzzy_candidate_limit: int = 3
    embedder: Literal["hashing", "openai"] = "hashing"
    embedding_model: str = "text-embedding-3-small"
    embedding_timeout_seconds: float = 10.0
    classifier: Literal["off", "fake", "llm"] = "off"
    classifier_model: str = "gpt-4o-mini"
    classifier_timeout_seconds: float = 10.0
    classifier_min_confidence: float = 0.7
    classifier_daily_budget: int = 500
    classifier_cache_ttl_seconds: int = 604800

    secret_key: SecretStr = SecretStr(_DEV_SECRET)
    llm_api_key: SecretStr | None = None

    @field_validator("db_app_role")
    @classmethod
    def _validate_role_identifier(cls, value: str) -> str:
        if value and not (value.replace("_", "a").isalnum() and not value[0].isdigit()):
            raise ValueError("DB_APP_ROLE must be a plain SQL identifier")
        return value

    @field_validator("llm_api_key", mode="before")
    @classmethod
    def _empty_secret_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    def ensure_production_safe(self) -> None:
        """Fail fast on insecure defaults when running outside local/test."""
        if self.environment in {"staging", "production"}:
            if self.secret_key.get_secret_value() == _DEV_SECRET:
                raise RuntimeError("SECRET_KEY must be set to a strong random value")
            if not self.db_app_role:
                raise RuntimeError("DB_APP_ROLE must be set outside of local/test")
            if self.extractor == "llm" and self.llm_api_key is None:
                raise RuntimeError("LLM_API_KEY must be set when EXTRACTOR=llm")
            if self.classifier == "llm" and self.llm_api_key is None:
                raise RuntimeError("LLM_API_KEY must be set when CLASSIFIER=llm")
            if self.embedder == "openai" and self.llm_api_key is None:
                raise RuntimeError("LLM_API_KEY must be set when EMBEDDER=openai")


@lru_cache
def get_settings() -> Settings:
    return Settings()
