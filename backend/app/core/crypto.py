from __future__ import annotations

import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings


class CryptoError(RuntimeError):
    """Raised when credential encryption or decryption fails."""


def _build_keyring() -> tuple[str, dict[str, Fernet]]:
    settings = get_settings()
    active_version = settings.rch_encryption_key_version
    keys: dict[str, Fernet] = {}
    try:
        keys[active_version] = Fernet(settings.rch_encryption_key.encode("utf-8"))
    except Exception as exc:
        raise CryptoError("Invalid RCH_ENCRYPTION_KEY configuration") from exc

    if settings.rch_previous_encryption_keys:
        for entry in settings.rch_previous_encryption_keys.split(","):
            entry = entry.strip()
            if not entry or ":" not in entry:
                continue
            ver, raw_key = entry.split(":", 1)
            try:
                keys[ver.strip()] = Fernet(raw_key.strip().encode("utf-8"))
            except Exception as exc:
                raise CryptoError(f"Invalid previous encryption key for version {ver}") from exc
    return active_version, keys


def encrypt_secret_dict(payload: dict[str, Any]) -> tuple[str, str]:
    """Encrypt a dictionary of secrets. Returns (key_version, ciphertext)."""
    active_version, keyring = _build_keyring()
    serialized = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    token = keyring[active_version].encrypt(serialized).decode("utf-8")
    return active_version, f"{active_version}:{token}"


def decrypt_secret_dict(ciphertext: str, key_version: str | None = None) -> dict[str, Any]:
    """Decrypt a versioned ciphertext back into a dictionary."""
    active_version, keyring = _build_keyring()
    version = key_version or active_version
    raw_token = ciphertext
    if ":" in ciphertext:
        prefix, rest = ciphertext.split(":", 1)
        if prefix in keyring:
            version = prefix
            raw_token = rest

    fernet = keyring.get(version)
    if fernet is None:
        raise CryptoError(f"Encryption key version '{version}' is not available")
    try:
        plaintext = fernet.decrypt(raw_token.encode("utf-8"))
    except InvalidToken as exc:
        raise CryptoError("Failed to decrypt credential payload") from exc
    data = json.loads(plaintext.decode("utf-8"))
    if not isinstance(data, dict):
        raise CryptoError("Decrypted credential payload is not a JSON object")
    return data
