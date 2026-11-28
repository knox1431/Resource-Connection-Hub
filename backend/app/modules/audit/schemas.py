from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel


class AuditEventResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    actor_user_id: uuid.UUID | None
    connection_id: uuid.UUID | None
    connector_id: str | None
    sync_run_id: uuid.UUID | None
    event_id: uuid.UUID | None
    workflow_execution_id: uuid.UUID | None
    correlation_id: str
    operation: str
    result: str
    error_category: str | None
    message: str | None
    details: dict[str, Any]
    created_at: datetime


class AuditEventListResponse(BaseModel):
    items: list[AuditEventResponse]
    total: int
    limit: int
    offset: int
