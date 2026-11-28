from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from app.modules.connector_registry.schemas import AuthMethodType, PaginationStrategyType


class ConnectionStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    ERROR = "error"
    REVOKED = "revoked"


class CreateConnectionRequest(BaseModel):
    connector_manifest_id: uuid.UUID
    name: str = Field(min_length=2, max_length=200)
    auth_method: AuthMethodType
    base_url: str = Field(min_length=8, max_length=1024)
    timeout_seconds: int = Field(default=15, ge=1, le=120)
    max_response_bytes: int = Field(default=5_242_880, ge=1024, le=20_971_520)
    rate_limit_rpm: int = Field(default=60, ge=1, le=10000)
    max_retries: int = Field(default=3, ge=0, le=10)
    extra_config: dict[str, Any] = Field(default_factory=dict)


class ConnectionResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    connector_manifest_id: uuid.UUID
    name: str
    status: ConnectionStatus
    auth_method: str
    base_url: str
    is_test_provider: bool
    timeout_seconds: int
    max_response_bytes: int
    rate_limit_rpm: int
    max_retries: int
    health_status: str
    last_health_check_at: datetime | None
    last_error_message: str | None
    extra_config: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class EndpointResourceDefinition(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    method: str = Field(pattern=r"^(GET|POST|PUT|PATCH|DELETE)$")
    path: str = Field(min_length=1, max_length=512, pattern=r"^/.*")
    headers: dict[str, str] = Field(default_factory=dict)
    query_params: list[str] = Field(default_factory=list)
    request_schema: dict[str, Any] = Field(default_factory=dict)
    response_schema: dict[str, Any] = Field(default_factory=dict)
    pagination_override: dict[str, Any] | None = None
    default_query_params: dict[str, Any] = Field(default_factory=dict)
    extra: dict[str, Any] = Field(default_factory=dict)


class PaginationRules(BaseModel):
    strategy: PaginationStrategyType = PaginationStrategyType.NONE
    page_size_param: str = "limit"
    default_page_size: int = Field(default=50, ge=1, le=1000)
    cursor_param: str = "cursor"
    cursor_response_path: str = "next_cursor"
    offset_param: str = "offset"
    items_path: str = "items"
    max_pages: int = Field(default=20, ge=1, le=200)


class TimeoutSettings(BaseModel):
    connect_seconds: float = Field(default=5.0, ge=0.2, le=60.0)
    read_seconds: float = Field(default=15.0, ge=0.2, le=120.0)
    write_seconds: float = Field(default=15.0, ge=0.2, le=120.0)


class RateLimitSettings(BaseModel):
    requests_per_minute: int = Field(default=60, ge=1, le=10000)
    respect_retry_after: bool = True
    max_retry_after_seconds: int = Field(default=60, ge=1, le=600)


class CreateIntegrationDefinitionRequest(BaseModel):
    base_url: str = Field(min_length=8, max_length=1024)
    default_headers: dict[str, str] = Field(default_factory=dict)
    default_query_params: dict[str, str] = Field(default_factory=dict)
    auth_reference: dict[str, Any] = Field(default_factory=dict)
    resources: list[EndpointResourceDefinition] = Field(min_length=1)
    pagination_rules: PaginationRules = Field(default_factory=PaginationRules)
    rate_limit_settings: RateLimitSettings = Field(default_factory=RateLimitSettings)
    timeout_settings: TimeoutSettings = Field(default_factory=TimeoutSettings)
    error_mappings: dict[str, str] = Field(default_factory=dict)


class ImportOpenAPIRequest(BaseModel):
    spec_content: str = Field(min_length=10)
    base_url_override: str | None = None
    pagination_rules: PaginationRules = Field(default_factory=PaginationRules)
    rate_limit_settings: RateLimitSettings = Field(default_factory=RateLimitSettings)
    timeout_settings: TimeoutSettings = Field(default_factory=TimeoutSettings)


class IntegrationDefinitionResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    connection_id: uuid.UUID
    version: int
    status: str
    base_url: str
    default_headers: dict[str, str]
    default_query_params: dict[str, str]
    auth_reference: dict[str, Any]
    resources: list[dict[str, Any]]
    pagination_rules: dict[str, Any]
    rate_limit_settings: dict[str, Any]
    timeout_settings: dict[str, Any]
    error_mappings: dict[str, str]
    openapi_source_checksum: str | None
    is_validated: bool
    validation_errors: list[str]
    created_at: datetime
    updated_at: datetime


class ExecuteRequestInput(BaseModel):
    resource_name: str = Field(min_length=1, max_length=120)
    path_params: dict[str, str] = Field(default_factory=dict)
    query_params: dict[str, Any] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    json_body: dict[str, Any] | None = None
    paginate: bool = False
    max_pages: int | None = Field(default=None, ge=1, le=200)
    idempotency_key: str | None = None


class ExecuteRequestResponse(BaseModel):
    status_code: int
    pages_fetched: int
    items: list[Any] | None = None
    data: Any
    headers_redacted: dict[str, str]
    correlation_id: str


class ProviderAdapterSummaryResponse(BaseModel):
    adapter_key: str
    provider_name: str
    product_name: str
    system_category: str
    supported_versions: list[str]
    adapter_version: str
    is_test_provider: bool
    implementation_stage: str
    description: str
    supported_auth_methods: list[str]
    required_config_fields: list[dict[str, Any]]
    optional_config_fields: list[dict[str, Any]]
    required_credential_fields_by_auth: dict[str, list[str]]
    required_scopes_or_permissions: list[str]
    supported_read_operations: list[str]
    supported_write_operations: list[str]
    resources: list[dict[str, Any]]
    pagination_strategies: list[str]
    default_pagination_rules: dict[str, Any]
    supports_webhooks: bool
    webhook_signature_header: str | None
    supports_polling: bool
    supports_token_refresh: bool
    supports_remote_revocation: bool
    health_probe_path: str
    known_restrictions: list[str]
    manifest_template: dict[str, Any]


class ValidateAdapterConfigRequest(BaseModel):
    base_url: str = Field(min_length=8, max_length=1024)
    auth_method: str = Field(min_length=2, max_length=64)
    extra_config: dict[str, Any] = Field(default_factory=dict)
    credential_payload: dict[str, Any] | None = None
    resolve_dns: bool = False


class ValidateAdapterConfigResponse(BaseModel):
    adapter_key: str
    configuration_valid: bool
    credentials_valid: bool | None = None
    overall_valid: bool
    normalized_base_url: str | None = None
    configuration_errors: list[str] = Field(default_factory=list)
    configuration_warnings: list[str] = Field(default_factory=list)
    credential_errors: list[str] = Field(default_factory=list)
    credential_warnings: list[str] = Field(default_factory=list)
    sanitized_extra_config: dict[str, Any] = Field(default_factory=dict)
    redacted_credential_summary: dict[str, Any] | None = None
