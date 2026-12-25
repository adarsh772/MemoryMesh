"""Structured logging must never emit fact contents (AGENTS.md rule 8)."""

from __future__ import annotations

import json
import logging

from app.core.logging import JsonFormatter, request_id_var


def test_formatter_only_emits_allowlisted_extras() -> None:
    token = request_id_var.set("req-123")
    try:
        record = logging.LogRecord(
            name="app.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="decision applied",
            args=(),
            exc_info=None,
        )
        record.event = "decision"
        record.tenant_id = "tenant-1"
        record.value = "SECRET FACT VALUE"
        record.raw_text = "raw ingested text"
        payload = json.loads(JsonFormatter().format(record))
    finally:
        request_id_var.reset(token)

    assert payload["request_id"] == "req-123"
    assert payload["event"] == "decision"
    assert payload["tenant_id"] == "tenant-1"
    assert "value" not in payload
    assert "raw_text" not in payload
    assert "SECRET" not in json.dumps(payload)
