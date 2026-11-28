from __future__ import annotations

from functools import lru_cache
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    rch_env: str = Field(default="development", alias="RCH_ENV")
    rch_app_name: str = Field(default="Resource Coordination Hub", alias="RCH_APP_NAME")
    rch_log_level: str = Field(default="INFO", alias="RCH_LOG_LEVEL")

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
        default="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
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
        default="dev-only-jwt-secret-change-in-production-minimum-32-bytes",
        alias="RCH_JWT_SECRET",
    )
    rch_access_token_expire_minutes: int = Field(
        default=480,
        alias="RCH_ACCESS_TOKEN_EXPIRE_MINUTES",
    )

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

    otel_service_name: str = Field(default="rch-backend", alias="OTEL_SERVICE_NAME")
    otel_exporter_otlp_endpoint: str = Field(default="", alias="OTEL_EXPORTER_OTLP_ENDPOINT")

    cors_origins: str = Field(
        default="http://localhost:3000,http://127.0.0.1:3000",
        alias="RCH_CORS_ORIGINS",
    )

    @property
    def allowed_test_hosts_set(self) -> set[str]:
        if not self.rch_allow_loopback_test_provider:
            return set()
        return {h.strip().lower() for h in self.rch_allowed_test_hosts.split(",") if h.strip()}

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
