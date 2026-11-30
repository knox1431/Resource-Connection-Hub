from __future__ import annotations

from functools import lru_cache
from cryptography.fernet import Fernet
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_DEV_JWT_SECRET = "dev-only-jwt-secret-change-in-production-minimum-32-bytes"
_DEFAULT_DEV_ENCRYPTION_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
_NON_PROD_ENVS = frozenset({"development", "test", "local"})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    rch_env: str = Field(default="development", alias="RCH_ENV")
    rch_app_name: str = Field(default="Resource Coordination Hub", alias="RCH_APP_NAME")
    rch_log_level: str = Field(default="INFO", alias="RCH_LOG_LEVEL")
    rch_public_base_url: str | None = Field(default=None, alias="RCH_PUBLIC_BASE_URL")

    database_url: str = Field(
        default="postgresql+psycopg://rch:rch_dev_password_change_me@localhost:5432/rch",
        alias="DATABASE_URL",
    )
    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")
    rabbitmq_url: str = Field(
        default="amqp://rch:rch_dev_password_change_me@localhost:5672/",
        alias="RABBITMQ_URL",
    )

    rch_encryption_key: str = Field(
        default=_DEFAULT_DEV_ENCRYPTION_KEY,
        alias="RCH_ENCRYPTION_KEY",
    )
    rch_encryption_key_version: str = Field(
        default="v1",
        alias="RCH_ENCRYPTION_KEY_VERSION",
    )
    rch_previous_encryption_keys: str = Field(
        default="",
        alias="RCH_PREVIOUS_ENCRYPTION_KEYS",
        description="Optional comma-separated version:key entries for key rotation",
    )

    rch_jwt_secret: str = Field(
        default=_DEFAULT_DEV_JWT_SECRET,
        alias="RCH_JWT_SECRET",
    )
    rch_access_token_expire_minutes: int = Field(
        default=15,
        alias="RCH_ACCESS_TOKEN_EXPIRE_MINUTES",
    )
    rch_refresh_token_expire_days: int = Field(
        default=7,
        alias="RCH_REFRESH_TOKEN_EXPIRE_DAYS",
    )
    rch_refresh_rate_limit_rpm: int = Field(
        default=30,
        alias="RCH_REFRESH_RATE_LIMIT_RPM",
    )
    rch_jwt_issuer: str = Field(
        default="rch-api",
        alias="RCH_JWT_ISSUER",
    )
    rch_jwt_audience_tenant: str = Field(
        default="rch-tenant-portal",
        alias="RCH_JWT_AUDIENCE_TENANT",
    )
    rch_jwt_audience_admin: str = Field(
        default="rch-super-admin",
        alias="RCH_JWT_AUDIENCE_ADMIN",
    )

    db_pool_size: int = Field(default=5, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(default=5, alias="DB_MAX_OVERFLOW")
    db_pool_recycle: int = Field(default=300, alias="DB_POOL_RECYCLE")
    db_pool_timeout: int = Field(default=30, alias="DB_POOL_TIMEOUT")

    @model_validator(mode="after")
    def validate_jwt_configuration(self) -> "Settings":
        env_norm = (self.rch_env or "").strip().lower()
        if self.rch_jwt_audience_tenant == self.rch_jwt_audience_admin:
            raise ValueError(
                "RCH_JWT_AUDIENCE_TENANT and RCH_JWT_AUDIENCE_ADMIN must be strictly distinct."
            )
        if "rch-api" in {self.rch_jwt_audience_tenant, self.rch_jwt_audience_admin}:
            raise ValueError(
                "Shared audience 'rch-api' is prohibited; use portal-specific audiences."
            )
        if env_norm not in _NON_PROD_ENVS:
            if self.rch_jwt_secret == _DEFAULT_DEV_JWT_SECRET:
                raise ValueError(
                    "RCH_JWT_SECRET must not use the default development secret outside development/test/local environments."
                )
            if len((self.rch_jwt_secret or "").encode("utf-8")) < 32:
                raise ValueError(
                    "RCH_JWT_SECRET must be at least 32 bytes in non-development environments."
                )
            if self.cors_origins == "http://localhost:3000,http://127.0.0.1:3000,http://localhost:3001,http://127.0.0.1:3001":
                raise ValueError(
                    "RCH_CORS_ORIGINS must be explicitly configured with the exact production portal origins."
                )
            for origin in self.cors_origins_list:
                lowered = origin.lower()
                if "*" in lowered or "localhost" in lowered or "127.0.0.1" in lowered:
                    raise ValueError(
                        f"Invalid production CORS origin '{origin}': wildcards and localhost origins are prohibited outside development."
                    )
            if self.rch_encryption_key == _DEFAULT_DEV_ENCRYPTION_KEY:
                raise ValueError(
                    "RCH_ENCRYPTION_KEY must not use the default development key outside development/test/local environments."
                )
            try:
                Fernet(self.rch_encryption_key.encode("utf-8"))
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "RCH_ENCRYPTION_KEY must be a valid Fernet key outside development/test/local environments."
                ) from exc
        return self

    # SSRF safety: private/loopback hosts are ALWAYS blocked unless explicitly
    # allowlisted in non-production dev/test mode for the Generic Local Test Provider.
    rch_allow_loopback_test_provider: bool = Field(
        default=False,
        alias="RCH_ALLOW_LOOPBACK_TEST_PROVIDER",
    )
    rch_allowed_test_hosts: str = Field(
        default="",
        alias="RCH_ALLOWED_TEST_HOSTS",
    )
    rch_sync_inline_in_tests: bool = Field(
        default=False,
        alias="RCH_SYNC_INLINE_IN_TESTS",
    )
    rch_scheduler_lock_ttl_seconds: int = Field(
        default=30,
        alias="RCH_SCHEDULER_LOCK_TTL_SECONDS",
    )
    rch_scheduler_interval_seconds: float = Field(
        default=5.0,
        alias="RCH_SCHEDULER_INTERVAL_SECONDS",
    )
    rch_stale_event_timeout_seconds: int = Field(
        default=300,
        alias="RCH_STALE_EVENT_TIMEOUT_SECONDS",
    )
    rch_stale_run_timeout_seconds: int = Field(
        default=600,
        alias="RCH_STALE_RUN_TIMEOUT_SECONDS",
    )
    rch_webhook_max_bytes: int = Field(
        default=1_048_576,
        alias="RCH_WEBHOOK_MAX_BYTES",
    )
    rch_webhook_rate_limit_rpm: int = Field(
        default=120,
        alias="RCH_WEBHOOK_RATE_LIMIT_RPM",
    )
    rch_webhook_hubspot_max_age_seconds: int = Field(
        default=300,
        alias="RCH_WEBHOOK_HUBSPOT_MAX_AGE_SECONDS",
    )
    rch_webhook_test_max_age_seconds: int = Field(
        default=300,
        alias="RCH_WEBHOOK_TEST_MAX_AGE_SECONDS",
    )
    rch_trusted_proxies: str = Field(
        default="",
        alias="RCH_TRUSTED_PROXIES",
    )

    otel_service_name: str = Field(default="rch-backend", alias="OTEL_SERVICE_NAME")
    otel_exporter_otlp_endpoint: str = Field(default="", alias="OTEL_EXPORTER_OTLP_ENDPOINT")

    cors_origins: str = Field(
        default="http://localhost:3000,http://127.0.0.1:3000,http://localhost:3001,http://127.0.0.1:3001",
        alias="RCH_CORS_ORIGINS",
    )

    @property
    def allowed_test_hosts_set(self) -> set[str]:
        if self.rch_env.strip().lower() not in _NON_PROD_ENVS or not self.rch_allow_loopback_test_provider:
            return set()
        return {h.strip().lower() for h in self.rch_allowed_test_hosts.split(",") if h.strip()}

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
