"""Pydantic schemas for manual identity resolution and external link management (Phase 5D.3)."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class IdentityAmbiguityResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    connection_id: uuid.UUID
    canonical_entity_type: str
    external_resource: str
    external_record_id: str
    candidate_entity_ids: list[str]
    incoming_payload_summary: dict[str, Any]
    match_reason: str
    status: str
    resolved_canonical_entity_id: uuid.UUID | None
    resolved_by_user_id: uuid.UUID | None
    resolved_at: datetime | None
    resolution_reason: str | None
    created_at: datetime
    updated_at: datetime


class IdentityAmbiguityListResponse(BaseModel):
    items: list[IdentityAmbiguityResponse]
    total: int
    limit: int
    offset: int


class ResolveAmbiguityRequest(BaseModel):
    action: Literal["link_existing", "create_new", "dismiss"]
    target_canonical_entity_id: uuid.UUID | None = None
    reason: str = Field(min_length=3, max_length=1000)
    sku: str | None = Field(default=None, max_length=120)
    vendor_code: str | None = Field(default=None, max_length=120)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Resolution reason must contain at least 3 non-whitespace characters.")
        return cleaned


class ResolveAmbiguityResponse(BaseModel):
    ambiguity: IdentityAmbiguityResponse
    external_link_id: uuid.UUID | None = None
    canonical_entity_id: uuid.UUID | None = None
    replayed_event_ids: list[uuid.UUID] = Field(default_factory=list)
    replay_statuses: dict[str, str] = Field(default_factory=dict)


class ManualLinkRequest(BaseModel):
    connection_id: uuid.UUID
    canonical_entity_type: str = Field(min_length=1, max_length=64)
    canonical_entity_id: uuid.UUID
    external_resource: str = Field(min_length=1, max_length=120)
    external_record_id: str = Field(min_length=1, max_length=256)
    reason: str = Field(min_length=3, max_length=1000)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Link reason must contain at least 3 non-whitespace characters.")
        return cleaned


class UnlinkExternalLinkResponse(BaseModel):
    unlinked_link_id: uuid.UUID
    organization_id: uuid.UUID
    connection_id: uuid.UUID
    canonical_entity_type: str
    canonical_entity_id: uuid.UUID
    external_resource: str
    external_record_id: str
    reason: str
