from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class DiscoveredFieldSchema(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    type: str = Field(min_length=1, max_length=64)
    required: bool = False
    read_only: bool = False


class DiscoveredRelationshipSchema(BaseModel):
    field: str = Field(min_length=1, max_length=120)
    target_resource: str = Field(min_length=1, max_length=120)


class ExplicitResourceCapabilityInput(BaseModel):
    resource_name: str = Field(min_length=1, max_length=120)
    endpoint_path: str | None = None
    fields: list[DiscoveredFieldSchema] = Field(min_length=1)
    relationships: list[DiscoveredRelationshipSchema] = Field(default_factory=list)
    supported_operations: list[str] = Field(min_length=1)


class RunDiscoveryRequest(BaseModel):
    metadata_path: str = "/meta/schema"
    explicit_fallback_resources: list[ExplicitResourceCapabilityInput] = Field(default_factory=list)


class DiscoveredCapabilityResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    connection_id: uuid.UUID
    resource_name: str
    discovery_source: str
    metadata_available: bool
    endpoint_path: str | None
    fields: list[dict[str, Any]]
    relationships: list[dict[str, Any]]
    supported_operations: list[str]
    unsupported_operations: list[str]
    supports_read: bool
    supports_write: bool
    supports_delete: bool
    discovered_at: datetime


class DiscoveryRunResult(BaseModel):
    connection_id: uuid.UUID
    metadata_supported: bool
    discovery_source: str
    message: str
    capabilities: list[DiscoveredCapabilityResponse]
