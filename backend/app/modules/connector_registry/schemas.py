from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, model_validator


class AuthMethodType(StrEnum):
    NONE = "none"
    OAUTH2_AUTH_CODE_PKCE = "oauth2_auth_code_pkce"
    OAUTH2_CLIENT_CREDENTIALS = "oauth2_client_credentials"
    API_KEY = "api_key"
    BEARER_TOKEN = "bearer_token"
    BASIC = "basic"


class OperationType(StrEnum):
    READ = "read"
    LIST = "list"
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"
    RESERVE = "reserve"
    COMPENSATE = "compensate"


class PaginationStrategyType(StrEnum):
    CURSOR = "cursor"
    OFFSET = "offset"
    LINK_HEADER = "link_header"
    NONE = "none"


class ManifestStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    DEPRECATED = "deprecated"


class ResourceCapability(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    operations: list[OperationType] = Field(min_length=1)
    supports_read: bool = True
    supports_write: bool = False
    supports_delete: bool = False
    supports_compensation: bool = False
    notes: str | None = None

    @model_validator(mode="after")
    def validate_operation_consistency(self) -> "ResourceCapability":
        ops = set(self.operations)
        if (OperationType.READ in ops or OperationType.LIST in ops) and not self.supports_read:
            raise ValueError(
                f"Resource '{self.name}' lists read/list operation but supports_read is False."
            )
        if (
            OperationType.CREATE in ops
            or OperationType.UPDATE in ops
            or OperationType.RESERVE in ops
        ) and not self.supports_write:
            raise ValueError(
                f"Resource '{self.name}' lists write operation but supports_write is False."
            )
        if OperationType.DELETE in ops and not self.supports_delete:
            raise ValueError(
                f"Resource '{self.name}' lists delete operation but supports_delete is False."
            )
        if OperationType.COMPENSATE in ops and not self.supports_compensation:
            raise ValueError(
                f"Resource '{self.name}' lists compensate operation but supports_compensation is False."
            )
        return self


class PaginationCapabilities(BaseModel):
    strategies: list[PaginationStrategyType] = Field(min_length=1)
    max_page_size: int = Field(default=100, ge=1, le=5000)
    default_page_size: int = Field(default=50, ge=1, le=5000)


class WebhookCapabilities(BaseModel):
    supported: bool = False
    signature_verification: bool = False
    signature_header: str | None = None
    event_types: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_webhook_signature(self) -> "WebhookCapabilities":
        if self.signature_verification and not self.supported:
            raise ValueError("signature_verification cannot be True when webhooks are unsupported.")
        if self.signature_verification and not self.signature_header:
            raise ValueError("signature_header is required when signature_verification is True.")
        return self


class PollingCapabilities(BaseModel):
    supported: bool = True
    min_interval_seconds: int = Field(default=60, ge=5, le=86400)
    supports_incremental_cursor: bool = False


class RateLimitBehavior(BaseModel):
    requests_per_minute: int = Field(default=60, ge=1, le=100000)
    burst_limit: int = Field(default=10, ge=1, le=10000)
    respects_retry_after: bool = True
    rate_limit_headers: list[str] = Field(default_factory=list)


class RegisterConnectorManifestRequest(BaseModel):
    connector_key: str = Field(min_length=2, max_length=120, pattern=r"^[a-z0-9][a-z0-9-_]*$")
    provider_name: str = Field(min_length=2, max_length=200)
    product_name: str = Field(min_length=2, max_length=200)
    product_version: str = Field(min_length=1, max_length=64)
    connector_version: str = Field(min_length=1, max_length=64, pattern=r"^[0-9]+\.[0-9]+\.[0-9]+([\-+][A-Za-z0-9.-]+)?$")
    is_test_provider: bool = False
    description: str | None = None

    auth_methods: list[AuthMethodType] = Field(min_length=1)
    supported_resources: list[ResourceCapability] = Field(min_length=1)
    supported_operations: list[OperationType] = Field(min_length=1)
    pagination_capabilities: PaginationCapabilities
    webhook_capabilities: WebhookCapabilities
    polling_capabilities: PollingCapabilities
    rate_limit_behavior: RateLimitBehavior
    known_restrictions: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_manifest_consistency(self) -> "RegisterConnectorManifestRequest":
        declared_ops = set(self.supported_operations)
        seen_names: set[str] = set()
        for res in self.supported_resources:
            if res.name in seen_names:
                raise ValueError(f"Duplicate resource definition '{res.name}' in manifest.")
            seen_names.add(res.name)
            unsupported = set(res.operations) - declared_ops
            if unsupported:
                raise ValueError(
                    f"Resource '{res.name}' declares operations not listed in supported_operations: "
                    f"{sorted(op.value for op in unsupported)}."
                )
        if not self.webhook_capabilities.supported and not self.polling_capabilities.supported:
            raise ValueError(
                "Connector manifest must support at least one synchronization mechanism "
                "(webhook or polling)."
            )
        return self


class UpdateManifestStatusRequest(BaseModel):
    status: ManifestStatus


class ConnectorManifestResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    connector_key: str
    provider_name: str
    product_name: str
    product_version: str
    connector_version: str
    status: ManifestStatus
    is_test_provider: bool
    description: str | None
    auth_methods: list[str]
    supported_resources: list[dict[str, Any]]
    supported_operations: list[str]
    read_write_capabilities: dict[str, Any]
    pagination_capabilities: dict[str, Any]
    webhook_capabilities: dict[str, Any]
    polling_capabilities: dict[str, Any]
    rate_limit_behavior: dict[str, Any]
    known_restrictions: list[str]
    manifest_checksum: str
    created_at: datetime
    updated_at: datetime
