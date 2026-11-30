from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.redaction import redact_data, redact_string
from app.core.telemetry import get_correlation_id
from app.modules.audit.models import AuditEvent
from app.modules.audit.schemas import AuditEventListResponse, AuditEventResponse


def record_audit_event(
    db: Session,
    *,
    organization_id: uuid.UUID,
    operation: str,
    result: str,
    actor_user_id: uuid.UUID | None = None,
    connection_id: uuid.UUID | None = None,
    connector_id: str | None = None,
    sync_run_id: uuid.UUID | None = None,
    event_id: uuid.UUID | None = None,
    workflow_execution_id: uuid.UUID | None = None,
    correlation_id: str | None = None,
    error_category: str | None = None,
    message: str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditEvent:
    """Persist an organization-scoped audit record with automatic secret redaction."""
    event = AuditEvent(
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        connection_id=connection_id,
        connector_id=connector_id,
        sync_run_id=sync_run_id,
        event_id=event_id,
        workflow_execution_id=workflow_execution_id,
        correlation_id=correlation_id or get_correlation_id(),
        operation=operation,
        result=result,
        error_category=error_category,
        message=redact_string(message) if message else None,
        details=redact_data(details or {}),
    )
    db.add(event)
    return event


def list_audit_events(
    db: Session,
    *,
    organization_id: uuid.UUID,
    operation: str | None = None,
    result: str | None = None,
    error_category: str | None = None,
    correlation_id: str | None = None,
    connection_id: uuid.UUID | None = None,
    sync_run_id: uuid.UUID | None = None,
    workflow_execution_id: uuid.UUID | None = None,
    limit: int = 50,
    offset: int = 0,
) -> AuditEventListResponse:
    filters = [AuditEvent.organization_id == organization_id]
    if operation:
        filters.append(AuditEvent.operation == operation)
    if result:
        filters.append(AuditEvent.result == result)
    if error_category:
        filters.append(AuditEvent.error_category == error_category)
    if correlation_id:
        filters.append(AuditEvent.correlation_id == correlation_id)
    if connection_id:
        filters.append(AuditEvent.connection_id == connection_id)
    if sync_run_id:
        filters.append(AuditEvent.sync_run_id == sync_run_id)
    if workflow_execution_id:
        filters.append(AuditEvent.workflow_execution_id == workflow_execution_id)

    total = db.execute(select(func.count()).select_from(AuditEvent).where(*filters)).scalar_one()
    rows = (
        db.execute(
            select(AuditEvent)
            .where(*filters)
            .order_by(AuditEvent.created_at.desc())
            .limit(min(max(limit, 1), 200))
            .offset(max(offset, 0))
        )
        .scalars()
        .all()
    )
    return AuditEventListResponse(
        items=[
            AuditEventResponse(
                id=r.id,
                organization_id=r.organization_id,
                actor_user_id=r.actor_user_id,
                connection_id=r.connection_id,
                connector_id=r.connector_id,
                sync_run_id=r.sync_run_id,
                event_id=r.event_id,
                workflow_execution_id=r.workflow_execution_id,
                correlation_id=r.correlation_id,
                operation=r.operation,
                result=r.result,
                error_category=r.error_category,
                message=r.message,
                details=r.details,
                created_at=r.created_at,
            )
            for r in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )
