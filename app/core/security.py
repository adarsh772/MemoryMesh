"""API key generation, hashing, and scope checks.

Keys are shown once, stored only as an HMAC-SHA256 digest (peppered with
``SECRET_KEY``) plus a short non-secret prefix for identification.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

KEY_PREFIX = "mm_"
PREFIX_LENGTH = 12

READ = "read"
WRITE = "write"
ADMIN = "admin"
ALLOWED_SCOPES: frozenset[str] = frozenset({READ, WRITE, ADMIN})

# Higher scopes imply the lower ones.
_IMPLIED: dict[str, frozenset[str]] = {
    READ: frozenset({READ}),
    WRITE: frozenset({READ, WRITE}),
    ADMIN: frozenset({READ, WRITE, ADMIN}),
}


class InvalidScopeError(ValueError):
    pass


def generate_api_key() -> tuple[str, str]:
    """Return ``(plaintext_key, prefix)``. The plaintext is never stored."""
    plaintext = KEY_PREFIX + secrets.token_urlsafe(32)
    return plaintext, plaintext[:PREFIX_LENGTH]


def hash_api_key(secret_key: str, api_key: str) -> str:
    """Deterministic digest used for storage and lookup."""
    return hmac.new(
        secret_key.encode("utf-8"),
        api_key.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def validate_scopes(scopes: list[str]) -> list[str]:
    unknown = sorted(set(scopes) - ALLOWED_SCOPES)
    if unknown:
        raise InvalidScopeError(f"unknown scopes: {', '.join(unknown)}")
    if not scopes:
        raise InvalidScopeError("at least one scope is required")
    return list(dict.fromkeys(scopes))


def has_scope(granted: list[str] | tuple[str, ...], required: str) -> bool:
    if required not in ALLOWED_SCOPES:
        raise InvalidScopeError(f"unknown scope: {required}")
    effective: set[str] = set()
    for scope in granted:
        effective.update(_IMPLIED.get(scope, frozenset()))
    return required in effective
