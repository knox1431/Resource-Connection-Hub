from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class UpsertGovernancePolicyRequest(BaseModel):
    entity_type: str = Field(min_length=2, max_length=64)
    field_sync_policies: dict[str, Any] = Field(default_factory=dict)
    sensitive_field_exclusions: list[str] = Field(default_factory=list)
    retention_days: int = Field(default=365, ge=1, le=3650)
    audit_retention_days: int = Field(default=730, ge=30, le=3650)
    ai_processing_authorized: bool = False
    ai_allowed_purposes: list[str] = Field(default_factory=list)


class GovernancePolicyResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    entity_type: str
    field_sync_policies: dict[str, Any]
    sensitive_field_exclusions: list[str]
    retention_days: int
    audit_retention_days: int
    ai_processing_authorized: bool
    ai_allowed_purposes: list[str]
    updated_at: datetime


class GovernedExportRequest(BaseModel):
    entity_type: str = Field(min_length=2, max_length=64)
    purpose: str = Field(min_length=3, max_length=200)


class GovernedDeleteRequest(BaseModel):
    entity_type: str = Field(min_length=2, max_length=64)
    entity_id: uuid.UUID
    reason: str = Field(min_length=3, max_length=200)
