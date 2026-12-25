"""Structured JSON logging with request correlation.

Only an allow-list of extra fields is emitted; fact contents and secrets must
never be logged (AGENTS.md rule 8). Use IDs such as ``fact_id``/``tenant_id``.
"""

from __future__ import annotations

import json
import logging
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from app.core.config import Settings

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

# Extra record attributes that are safe to serialize.
_ALLOWED_EXTRA = (
    "event",
    "tenant_id",
    "fact_id",
    "entity_id",
    "api_key_id",
    "http_method",
    "http_path",
    "http_status",
    "duration_ms",
    "error_type",
    "queue_shard",
    "queue_lag",
    "worker",
    "action",
    "method",
    "model",
    "status",
)

_CONFIGURED = False


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }

        request_id = request_id_var.get()
        if request_id:
            payload["request_id"] = request_id

        for key in _ALLOWED_EXTRA:
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, separators=(",", ":"), default=str)


class ConsoleFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        request_id = request_id_var.get()
        suffix = f" request_id={request_id}" if request_id else ""
        return f"{self.formatTime(record, '%Y-%m-%dT%H:%M:%S')} " \
               f"{record.levelname:<8} {record.name}: {record.getMessage()}{suffix}"


def configure_logging(settings: Settings) -> None:
    """Install a single formatted root handler per process."""
    global _CONFIGURED

    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    if _CONFIGURED:
        logging.getLogger().setLevel(level)
        return

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if settings.log_format == "json" else ConsoleFormatter())

    root = logging.getLogger()
    root.setLevel(level)
    root.addHandler(handler)

    # Uvicorn access logs are replaced by our structured request middleware.
    logging.getLogger("uvicorn.access").disabled = True

    _CONFIGURED = True
