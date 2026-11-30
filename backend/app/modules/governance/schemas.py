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


class CreateDeletionRequestPayload(BaseModel):
    scope_type: str = Field(pattern=r"^(entity|connection|tenant_canonical_data)$")
    entity_type: str | None = Field(default=None, max_length=64)
    entity_id: uuid.UUID | None = None
    connection_id: uuid.UUID | None = None
    reason: str = Field(min_length=5, max_length=1000)


class ApproveDeletionRequestPayload(BaseModel):
    review_notes: str | None = Field(default=None, max_length=1000)


class RejectDeletionRequestPayload(BaseModel):
    reason: str = Field(min_length=3, max_length=1000)


class DeletionRequestResponse(BaseModel):
    id: uuid.UUID
    ticket_reference: str
    organization_id: uuid.UUID
    organization_name: str | None = None
    requested_by_user_id: uuid.UUID | None = None
    scope_type: str
    entity_type: str | None = None
    entity_id: uuid.UUID | None = None
    connection_id: uuid.UUID | None = None
    reason: str
    status: str
    reviewed_by_user_id: uuid.UUID | None = None
    review_notes: str | None = None
    execution_summary: dict[str, Any] | None = None
    error_message: str | None = None
    reviewed_at: datetime | None = None
    resolved_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class CollectedDataItem(BaseModel):
    link_id: uuid.UUID
    provider: str | None = None
    connection_id: uuid.UUID
    connection_name: str | None = None
    resource: str
    external_record_id: str
    canonical_entity: str
    canonical_entity_id: uuid.UUID
    mapped_fields: list[str]
    historical_records_count: int
    last_synchronized_at: datetime
    collection_frequency: str
    source_of_truth: str
    collection_purpose: str
    ai_processing_authorized: bool
    ai_allowed_purposes: list[str]
    data_quality_status: str
    retention_days: int
    export_eligible: bool
    deletion_eligible: bool


class CollectedDataPageResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[CollectedDataItem]


class HistoricalCoverageResponse(BaseModel):
    canonical_records_count: int
    historical_events_count: int
    inventory_snapshots_count: int
    connected_sources_count: int
    data_quality_issues_count: int
    missing_governance_policies_count: int
    latest_collection_at: datetime | None = None
    domains: dict[str, dict[str, Any]]
    ai_authorized_entities: list[str]


class HistoricalBusinessEventResponse(BaseModel):
    id: uuid.UUID
    domain: str
    event_type: str
    canonical_entity_type: str
    canonical_entity_id: uuid.UUID | None = None
    product_id: uuid.UUID | None = None
    location_id: uuid.UUID | None = None
    sku: str | None = None
    provider_key: str | None = None
    external_record_id: str | None = None
    collection_method: str
    observation_at: datetime
    ingested_at: datetime
    is_late_event: bool
    quantity: float | None = None
    original_unit: str | None = None
    normalized_unit: str | None = None
    unit_price: float | None = None
    currency: str | None = None
    data_quality_status: str
    quality_issues: list[str]


class InventorySnapshotResponse(BaseModel):
    id: uuid.UUID
    product_id: uuid.UUID
    location_id: uuid.UUID | None = None
    sku: str | None = None
    on_hand_qty: float
    reserved_qty: float
    available_qty: float
    incoming_qty: float
    damaged_qty: float
    blocked_qty: float
    original_unit: str | None = None
    normalized_unit: str | None = None
    provider_key: str | None = None
    collection_method: str
    observation_at: datetime
    ingested_at: datetime
    data_quality_status: str
    quality_issues: list[str]
