from __future__ import annotations

import re
from typing import Any

REDACTED_VALUE = "[REDACTED]"

SENSITIVE_KEY_FRAGMENTS = (
    "secret",
    "password",
    "passwd",
    "token",
    "api_key",
    "apikey",
    "x-api-key",
    "authorization",
    "cookie",
    "private_key",
    "credential",
    "client_secret",
    "refresh_token",
    "access_token",
    "code_verifier",
    "webhook_secret",
    "signing_secret",
    "encrypted_payload",
    "password_hash",
)

_HEADER_BEARER_RE = re.compile(r"(?i)(Bearer|Basic)\s+[A-Za-z0-9\-._~+/]+=*")
_TELEGRAM_BOT_PATH_RE = re.compile(
    r"(?i)(https://api\.telegram\.org/bot)[0-9]+(?::|%3a)[A-Za-z0-9_-]+"
)
_INLINE_SECRET_RE = re.compile(
    r"(?i)(access_token|refresh_token|client_secret|api_key|password|token)\s*[:=]\s*['\"]?[^\s,'\"&}]+['\"]?"
)


SAFE_METADATA_KEYS = frozenset(
    {
        "has_refresh_token",
        "rotated_refresh_token",
        "token_url",
        "authorize_url",
        "revoke_url",
        "api_key_in",
        "api_key_header",
        "api_key_query_param",
        "credential_id",
        "token_expires_at",
    }
)


def is_sensitive_key(key: str) -> bool:
    lowered = key.lower().strip()
    if lowered in SAFE_METADATA_KEYS:
        return False
    return any(fragment in lowered for fragment in SENSITIVE_KEY_FRAGMENTS)


def redact_string(value: str) -> str:
    redacted = _HEADER_BEARER_RE.sub(r"\1 [REDACTED]", value)
    redacted = _INLINE_SECRET_RE.sub(r"\1=[REDACTED]", redacted)
    return _TELEGRAM_BOT_PATH_RE.sub(r"\1[REDACTED]", redacted)


def redact_data(value: Any, *, max_depth: int = 12) -> Any:
    """Recursively redact secrets from nested dicts, lists, and strings."""
    if max_depth <= 0:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if is_sensitive_key(key_str):
                sanitized[key_str] = REDACTED_VALUE
            else:
                sanitized[key_str] = redact_data(v, max_depth=max_depth - 1)
        return sanitized
    if isinstance(value, list):
        return [redact_data(item, max_depth=max_depth - 1) for item in value]
    if isinstance(value, tuple):
        return [redact_data(item, max_depth=max_depth - 1) for item in value]
    if isinstance(value, str):
        return redact_string(value)
    return value
