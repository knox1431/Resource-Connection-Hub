from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import TenantContext, get_tenant_context
from app.modules.audit import service
from app.modules.audit.schemas import AuditEventListResponse

router = APIRouter(tags=["Audit & Observability"])


@router.get("/api/v1/audit-events", response_model=AuditEventListResponse)
def get_audit_events(
    operation: str | None = Query(default=None),
    result: str | None = Query(default=None),
    error_category: str | None = Query(default=None),
    correlation_id: str | None = Query(default=None),
    connection_id: uuid.UUID | None = Query(default=None),
    sync_run_id: uuid.UUID | None = Query(default=None),
    workflow_execution_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> AuditEventListResponse:
    return service.list_audit_events(
        db,
        organization_id=ctx.organization_id,
        operation=operation,
        result=result,
        error_category=error_category,
        correlation_id=correlation_id,
        connection_id=connection_id,
        sync_run_id=sync_run_id,
        workflow_execution_id=workflow_execution_id,
        limit=limit,
        offset=offset,
    )
