"""Phase 5E.1A — JWT and Configuration Hardening tests."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text

from app.core.config import Settings, get_settings
from app.core.database import get_engine, reset_engine
from app.core.errors import UnauthorizedError
from app.core.security import create_access_token, decode_access_token


# ---------------------------------------------------------------------------
# 1-6: Secret validation
# ---------------------------------------------------------------------------


def test_dev_test_local_accept_default_secret() -> None:
    for env_val in ("development", "test", "local", "DEVELOPMENT", "Test", " LOCAL "):
        s = Settings(RCH_ENV=env_val, _env_file=None)
        assert s.rch_jwt_secret.startswith("dev-only-")
        assert s.rch_access_token_expire_minutes == 15


def test_production_rejects_default_secret_without_exposing_it() -> None:
    with pytest.raises(ValueError) as exc_info:
        Settings(RCH_ENV="production", _env_file=None)
    msg = str(exc_info.value)
    assert "default development secret" in msg
    assert "dev-only-jwt-secret" not in msg


def test_production_rejects_default_encryption_key_without_exposing_it() -> None:
    with pytest.raises(ValueError) as exc_info:
        Settings(
            RCH_ENV="production",
            RCH_JWT_SECRET="prod-strong-jwt-signing-key-32-bytes-minimum-ok",
            RCH_CORS_ORIGINS="https://app.example.test,https://admin.example.test",
            _env_file=None,
        )
    msg = str(exc_info.value)
    assert "default development key" in msg
    assert "AAAAAAAAAAAAAAAA" not in msg


def test_production_rejects_short_secret() -> None:
    short_secret = "too-short-secret-under-32-bytes"
    assert len(short_secret.encode("utf-8")) < 32
    with pytest.raises(ValueError) as exc_info:
        Settings(RCH_ENV="PRODUCTION", RCH_JWT_SECRET=short_secret, _env_file=None)
    msg = str(exc_info.value)
    assert "at least 32 bytes" in msg
    assert short_secret not in msg


def test_production_accepts_strong_secret_and_valid_fernet_key() -> None:
    strong_secret = "prod-strong-jwt-signing-key-32-bytes-minimum-ok"
    s = Settings(
        RCH_ENV="Production",
        RCH_JWT_SECRET=strong_secret,
        RCH_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"),
        RCH_CORS_ORIGINS="https://app.example.test,https://admin.example.test",
        _env_file=None,
    )
    assert s.rch_jwt_secret == strong_secret
    assert s.rch_jwt_issuer == "rch-api"
    assert s.rch_jwt_audience_tenant == "rch-tenant-portal"
    assert s.rch_jwt_audience_admin == "rch-super-admin"


def test_production_rejects_invalid_fernet_key_without_exposing_it() -> None:
    invalid_key = "prod-invalid-fernet-key-must-not-be-returned"
    with pytest.raises(ValueError) as exc_info:
        Settings(
            RCH_ENV="production",
            RCH_JWT_SECRET="prod-strong-jwt-signing-key-32-bytes-minimum-ok",
            RCH_ENCRYPTION_KEY=invalid_key,
            RCH_CORS_ORIGINS="https://app.example.test,https://admin.example.test",
            _env_file=None,
        )
    message = str(exc_info.value)
    assert "RCH_ENCRYPTION_KEY must be a valid Fernet key" in message
    assert invalid_key not in message


def test_production_requires_explicit_cors_origins() -> None:
    with pytest.raises(ValueError, match="RCH_CORS_ORIGINS must be explicitly configured"):
        Settings(
            RCH_ENV="production",
            RCH_JWT_SECRET="prod-strong-jwt-signing-key-32-bytes-minimum-ok",
            _env_file=None,
        )


# ---------------------------------------------------------------------------
# 7-16: JWT claims & strict validation
# ---------------------------------------------------------------------------


def test_created_token_contains_all_required_claims_and_15m_exp(monkeypatch) -> None:
    monkeypatch.setenv("RCH_ENV", "test")
    monkeypatch.delenv("RCH_ACCESS_TOKEN_EXPIRE_MINUTES", raising=False)
    get_settings.cache_clear()
    try:
        uid = uuid.uuid4()
        org_id = uuid.uuid4()
        token = create_access_token(
            user_id=uid,
            email="sec@example.com",
            default_organization_id=org_id,
        )
        claims = decode_access_token(token)
        for req_claim in ("sub", "email", "org_id", "iat", "exp", "iss", "aud", "jti", "token_type"):
            assert req_claim in claims
        assert claims["sub"] == str(uid)
        assert claims["email"] == "sec@example.com"
        assert claims["org_id"] == str(org_id)
        assert claims["iss"] == "rch-api"
        assert claims["aud"] == "rch-tenant-portal"
        assert claims["token_type"] == "access"
        uuid.UUID(claims["jti"])
        assert claims["exp"] - claims["iat"] == 15 * 60

        # Unique JTI per token
        token2 = create_access_token(user_id=uid, email="sec@example.com", default_organization_id=org_id)
        assert decode_access_token(token2)["jti"] != claims["jti"]
    finally:
        get_settings.cache_clear()


def test_jwt_validation_rejects_bad_issuer_audience_missing_claims_type_exp_sig_malformed(
    monkeypatch,
) -> None:
    monkeypatch.setenv("RCH_ENV", "test")
    get_settings.cache_clear()
    try:
        settings = get_settings()
        now = datetime.now(timezone.utc)
        base_claims = {
            "sub": str(uuid.uuid4()),
            "email": "u@example.com",
            "org_id": str(uuid.uuid4()),
            "iss": settings.rch_jwt_issuer,
            "aud": settings.rch_jwt_audience_tenant,
            "jti": str(uuid.uuid4()),
            "token_type": "access",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        }

        # Wrong issuer
        bad_iss = jwt.encode({**base_claims, "iss": "wrong-issuer"}, settings.rch_jwt_secret, algorithm="HS256")
        with pytest.raises(UnauthorizedError):
            decode_access_token(bad_iss)

        # Wrong audience
        bad_aud = jwt.encode({**base_claims, "aud": "wrong-aud"}, settings.rch_jwt_secret, algorithm="HS256")
        with pytest.raises(UnauthorizedError):
            decode_access_token(bad_aud)

        # Missing required claims (e.g., missing jti / token_type / iss)
        for missing_key in ("jti", "token_type", "iss", "aud", "sub"):
            incomplete = {k: v for k, v in base_claims.items() if k != missing_key}
            tok = jwt.encode(incomplete, settings.rch_jwt_secret, algorithm="HS256")
            with pytest.raises(UnauthorizedError):
                decode_access_token(tok)

        # Incorrect token_type
        wrong_type = jwt.encode({**base_claims, "token_type": "refresh"}, settings.rch_jwt_secret, algorithm="HS256")
        with pytest.raises(UnauthorizedError):
            decode_access_token(wrong_type)

        # Expired token
        expired = jwt.encode(
            {
                **base_claims,
                "iat": int((now - timedelta(minutes=30)).timestamp()),
                "exp": int((now - timedelta(minutes=5)).timestamp()),
            },
            settings.rch_jwt_secret,
            algorithm="HS256",
        )
        with pytest.raises(UnauthorizedError):
            decode_access_token(expired)

        # Invalid signature
        bad_sig = jwt.encode(base_claims, "completely-different-signing-secret-32-bytes", algorithm="HS256")
        with pytest.raises(UnauthorizedError):
            decode_access_token(bad_sig)

        # Malformed token
        with pytest.raises(UnauthorizedError):
            decode_access_token("not.a.valid.jwt.token")
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 17-19: Database pool configuration (PostgreSQL & SQLite)
# ---------------------------------------------------------------------------


def test_db_pool_settings_loaded_and_applied_to_postgresql_and_sqlite(monkeypatch) -> None:
    monkeypatch.setenv("DB_POOL_SIZE", "7")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "3")
    monkeypatch.setenv("DB_POOL_RECYCLE", "180")
    monkeypatch.setenv("DB_POOL_TIMEOUT", "15")
    get_settings.cache_clear()
    reset_engine()
    try:
        s = get_settings()
        assert s.db_pool_size == 7
        assert s.db_max_overflow == 3
        assert s.db_pool_recycle == 180
        assert s.db_pool_timeout == 15

        # PostgreSQL engine receives pool kwargs
        monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://rch:pass@localhost:5432/rch_test")
        get_settings.cache_clear()
        reset_engine()
        pg_engine = get_engine()
        assert pg_engine.pool.size() == 7
        assert pg_engine.pool._max_overflow == 3
        assert pg_engine.pool._recycle == 180
        assert pg_engine.pool._timeout == 15

        # SQLite engine works without incompatible pool kwargs
        monkeypatch.setenv("DATABASE_URL", "sqlite:///:memory:")
        get_settings.cache_clear()
        reset_engine()
        sqlite_engine = get_engine()
        with sqlite_engine.connect() as conn:
            assert conn.execute(text("SELECT 1")).scalar() == 1
    finally:
        get_settings.cache_clear()
        reset_engine()
