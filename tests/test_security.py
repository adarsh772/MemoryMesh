"""API key hashing and scope hierarchy."""

from __future__ import annotations

import pytest

from app.core.security import (
    InvalidScopeError,
    generate_api_key,
    has_scope,
    hash_api_key,
    validate_scopes,
)

SECRET = "unit-test-secret"


def test_generated_keys_are_unique_and_prefixed() -> None:
    first, first_prefix = generate_api_key()
    second, _ = generate_api_key()
    assert first.startswith("mm_")
    assert first != second
    assert first.startswith(first_prefix)


def test_hash_is_deterministic_and_peppered() -> None:
    key, _ = generate_api_key()
    assert hash_api_key(SECRET, key) == hash_api_key(SECRET, key)
    assert hash_api_key(SECRET, key) != hash_api_key("other-secret", key)
    assert key not in hash_api_key(SECRET, key)


@pytest.mark.parametrize(
    ("granted", "required", "expected"),
    [
        (["read"], "read", True),
        (["read"], "write", False),
        (["write"], "read", True),
        (["write"], "write", True),
        (["admin"], "read", True),
        (["admin"], "write", True),
        (["admin"], "admin", True),
        (["write"], "admin", False),
    ],
)
def test_scope_hierarchy(granted: list[str], required: str, expected: bool) -> None:
    assert has_scope(granted, required) is expected


def test_invalid_scopes_rejected() -> None:
    with pytest.raises(InvalidScopeError):
        validate_scopes(["read", "root"])
    with pytest.raises(InvalidScopeError):
        validate_scopes([])
    assert validate_scopes(["read", "read", "write"]) == ["read", "write"]


def test_unknown_required_scope_raises() -> None:
    with pytest.raises(InvalidScopeError):
        has_scope(["admin"], "superuser")


def test_production_rejects_insecure_defaults() -> None:
    from app.core.config import Settings

    settings = Settings(
        environment="production",
        secret_key="change-me-to-a-long-random-string",
        db_app_role="memorymesh_app",
    )
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        settings.ensure_production_safe()

    settings = Settings(
        environment="production",
        secret_key="a-real-secret",
        db_app_role="",
    )
    with pytest.raises(RuntimeError, match="DB_APP_ROLE"):
        settings.ensure_production_safe()
