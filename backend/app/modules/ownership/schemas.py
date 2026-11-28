from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, model_validator


class OwnershipStrategy(StrEnum):
    AUTHORITATIVE_SOURCE = "authoritative_source"
    SOURCE_PRIORITY = "source_priority"
    SAFE_LWW = "safe_lww"
    MANUAL_REVIEW = "manual_review"
    EXPLICIT_MERGE = "explicit_merge"


class UpsertOwnershipPolicyRequest(BaseModel):
    entity_type: str = Field(min_length=2, max_length=64)
    field_name: str = Field(default="*", min_length=1, max_length=120)
    strategy: OwnershipStrategy
    authoritative_connection_id: uuid.UUID | None = None
    priority_connection_ids: list[uuid.UUID] = Field(default_factory=list)
    merge_rule: str | None = Field(
        default=None, pattern=r"^(prefer_non_null|keep_existing|max_numeric)$"
    )
    require_reliable_timestamp: bool = True
    block_silent_overwrite: bool = True

    @model_validator(mode="after")
    def validate_strategy_fields(self) -> "UpsertOwnershipPolicyRequest":
        if self.strategy == OwnershipStrategy.AUTHORITATIVE_SOURCE and not self.authoritative_connection_id:
            raise ValueError("authoritative_connection_id is required for authoritative_source strategy.")
        if self.strategy == OwnershipStrategy.SOURCE_PRIORITY and not self.priority_connection_ids:
            raise ValueError("priority_connection_ids must not be empty for source_priority strategy.")
        if self.strategy == OwnershipStrategy.EXPLICIT_MERGE and not self.merge_rule:
            raise ValueError("merge_rule is required for explicit_merge strategy.")
        return self


class OwnershipPolicyResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    entity_type: str
    field_name: str
    strategy: str
    authoritative_connection_id: uuid.UUID | None
    priority_connection_ids: list[str]
    merge_rule: str | None
    require_reliable_timestamp: bool
    block_silent_overwrite: bool
    updated_at: datetime


class EvaluateUpdateRequest(BaseModel):
    entity_type: str
    entity_id: str
    field_name: str
    existing_value: Any
    incoming_value: Any
    existing_source_connection_id: uuid.UUID | None = None
    incoming_source_connection_id: uuid.UUID | None = None
    existing_updated_at: datetime | None = None
    incoming_updated_at: datetime | None = None
    incoming_timestamp_reliable: bool = True


class EvaluateUpdateResponse(BaseModel):
    decision: str  # apply_incoming | keep_existing | conflict_queued
    resulting_value: Any
    conflict_id: uuid.UUID | None = None
    protected_field: bool
    reason: str


class OwnershipConflictResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    entity_type: str
    entity_id: str
    field_name: str
    existing_value: Any
    incoming_value: Any
    existing_source_connection_id: uuid.UUID | None
    incoming_source_connection_id: uuid.UUID | None
    policy_strategy: str
    reason: str
    status: str
    resolution_action: str | None
    resolved_value: Any
    resolved_by_user_id: uuid.UUID | None
    resolved_at: datetime | None
    created_at: datetime


class ResolveConflictRequest(BaseModel):
    resolution_action: str = Field(pattern=r"^(keep_existing|accept_incoming|custom_value)$")
    custom_value: Any = None
