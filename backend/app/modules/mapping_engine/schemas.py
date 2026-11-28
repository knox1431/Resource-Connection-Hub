from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class TransformType(StrEnum):
    NONE = "none"
    TRIM = "trim"
    LOWER = "lower"
    UPPER = "upper"
    TO_NUMBER = "to_number"
    TO_INT = "to_int"
    TO_STRING = "to_string"
    TO_BOOL = "to_bool"
    PREFIX = "prefix"
    SUFFIX = "suffix"
    MAP_ENUM = "map_enum"
    FALSE_TO_NULL = "false_to_null"
    ARRAY_INDEX = "array_index"
    ISO_DATETIME = "iso_datetime"


class FieldMappingRule(BaseModel):
    source_field: str | None = None
    target_field: str = Field(min_length=1, max_length=120)
    target_type: str | None = None
    transform: TransformType = TransformType.NONE
    transform_args: dict[str, Any] = Field(default_factory=dict)
    default_value: Any = None
    required: bool = False


class CreateFieldMappingRequest(BaseModel):
    connection_id: uuid.UUID
    external_resource: str = Field(min_length=1, max_length=120)
    canonical_entity_type: str = Field(min_length=1, max_length=64)
    origin: str = Field(default="manual", pattern=r"^(manual|assisted_suggestion)$")
    rules: list[FieldMappingRule] = Field(min_length=1)


class SuggestMappingRequest(BaseModel):
    connection_id: uuid.UUID
    external_resource: str = Field(min_length=1, max_length=120)
    canonical_entity_type: str = Field(min_length=1, max_length=64)
    sample_fields: list[str] = Field(default_factory=list)


class SuggestMappingResponse(BaseModel):
    canonical_entity_type: str
    is_high_impact: bool
    requires_review_before_activation: bool
    suggested_rules: list[dict[str, Any]]
    unmatched_canonical_required_fields: list[str]


class TestMappingRequest(BaseModel):
    sample_payload: dict[str, Any]


class TestMappingResponse(BaseModel):
    valid: bool
    canonical_output: dict[str, Any]
    unknown_fields: dict[str, Any]
    errors: list[str]


class ReviewMappingRequest(BaseModel):
    notes: str | None = None


class FieldMappingResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    connection_id: uuid.UUID
    external_resource: str
    canonical_entity_type: str
    version: int
    status: str
    origin: str
    is_high_impact: bool
    requires_review: bool
    reviewed_by_user_id: uuid.UUID | None
    reviewed_at: datetime | None
    rules: list[dict[str, Any]]
    validation_errors: list[str]
    is_valid: bool
    created_at: datetime
    updated_at: datetime


class FieldMappingHistoryResponse(BaseModel):
    id: uuid.UUID
    field_mapping_id: uuid.UUID
    actor_user_id: uuid.UUID | None
    action: str
    notes: str | None
    created_at: datetime
