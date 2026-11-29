from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class SyncMode(StrEnum):
    WEBHOOK = "webhook"
    SCHEDULED_POLL = "scheduled_poll"
    MANUAL = "manual"
    BACKFILL = "backfill"
    RECONCILIATION = "reconciliation"


class TriggerSyncRequest(BaseModel):
    connection_id: uuid.UUID
    mode: SyncMode = SyncMode.MANUAL
    resource_operation_name: str = Field(min_length=1, max_length=120)
    external_resource: str = Field(min_length=1, max_length=120)
    canonical_entity_type: str = Field(min_length=1, max_length=64)
    process_immediately: bool = True
    max_attempts: int = Field(default=3, ge=1, le=10)


class ConfigureWebhookSecretRequest(BaseModel):
    webhook_secret: str = Field(min_length=8, max_length=256)


class SyncRunResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    connection_id: uuid.UUID
    mode: str
    external_resource: str
    canonical_entity_type: str
    status: str
    delivery_guarantee: str = "at_least_once_with_idempotent_deduplication"
    events_enqueued: int
    events_deduplicated: int
    events_processed: int
    events_failed: int
    events_dead_lettered: int
    cursor_before: str | None
    cursor_after: str | None
    correlation_id: str
    started_at: datetime
    completed_at: datetime | None
    error_message: str | None


class SyncEventResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    connection_id: uuid.UUID
    sync_run_id: uuid.UUID | None
    source_mode: str
    dedup_key: str
    external_resource: str
    canonical_entity_type: str
    external_record_id: str
    status: str
    attempt_count: int
    max_attempts: int
    replay_count: int
    next_retry_at: datetime | None
    last_error_category: str | None
    last_error_message: str | None
    correlation_id: str
    processed_at: datetime | None
    created_at: datetime


class WebhookIngestResponse(BaseModel):
    accepted: bool
    deduplicated: bool
    event_id: uuid.UUID | None
    status: str
    events_enqueued: int = 1
    event_ids: list[uuid.UUID] = Field(default_factory=list)
    delivery_guarantee: str = "at_least_once_with_idempotent_deduplication"
    correlation_id: str


class CreateWebhookSubscriptionRequest(BaseModel):
    event_types: list[str] = Field(min_length=1)
    target_url: str = Field(min_length=1, max_length=1024)
    hubspot_app_id: str | None = Field(default=None, max_length=128)
    hubspot_developer_api_key: str | None = Field(default=None, max_length=512)


class SyncCheckpointResponse(BaseModel):
    id: uuid.UUID
    connection_id: uuid.UUID
    external_resource: str
    canonical_entity_type: str
    cursor_value: str | None
    poll_interval_seconds: int
    last_polled_at: datetime | None
    next_poll_at: datetime | None
