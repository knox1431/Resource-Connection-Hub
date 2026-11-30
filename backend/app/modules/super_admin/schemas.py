from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel

from app.modules.identity.schemas import UserResponse


class SuperAdminAuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


class ServiceHealthItem(BaseModel):
    service: str
    status: str  # healthy | degraded | unavailable | unknown
    last_checked_at: datetime
    latency_ms: float | None = None
    detail: str
    instances: list[dict[str, Any]] = []


class PlatformHealthResponse(BaseModel):
    overall_status: str
    environment: str
    checked_at: datetime
    services: list[ServiceHealthItem]


class SuperAdminOverviewResponse(BaseModel):
    environment: str
    generated_at: datetime
    tenants: dict[str, int]
    integrations: dict[str, int]
    synchronization: dict[str, int]
    workflows: dict[str, int]
    workers: dict[str, Any]
    scheduler: dict[str, Any]
    infrastructure: PlatformHealthResponse


class SuperAdminTenantSummary(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    is_active: bool
    status: str
    created_at: datetime
    member_count: int
    connections_total: int
    connections_healthy: int
    connections_failed: int
    last_sync_at: datetime | None = None
    sync_runs_failed: int
    pending_workflows: int


class TenantConnectionHealthSummary(BaseModel):
    id: uuid.UUID
    name: str
    connector_key: str | None = None
    status: str
    health_status: str
    last_health_check_at: datetime | None = None
    last_error_message: str | None = None


class SuperAdminTenantDetailResponse(BaseModel):
    tenant: SuperAdminTenantSummary
    connections: list[TenantConnectionHealthSummary]
    recent_sync_runs: list[dict[str, Any]]


class SuperAdminActivityItem(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    organization_name: str | None = None
    actor_user_id: uuid.UUID | None = None
    resource_id: uuid.UUID | None = None
    correlation_id: str
    operation: str
    result: str
    error_category: str | None = None
    message: str
    created_at: datetime
