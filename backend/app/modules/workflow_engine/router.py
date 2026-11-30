from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import (
    APPROVER_ROLES,
    OPERATOR_ROLES,
    TenantContext,
    get_tenant_context,
    require_roles,
)
from app.modules.workflow_engine import service
from app.modules.workflow_engine.schemas import (
    ApproveWorkflowRequest,
    StartOrderToProcurementRequest,
    WorkflowExecutionResponse,
)

router = APIRouter(tags=["Workflow Engine"])


@router.post(
    "/api/v1/workflows/order-to-procurement",
    response_model=WorkflowExecutionResponse,
    status_code=status.HTTP_201_CREATED,
)
def start_o2p(
    payload: StartOrderToProcurementRequest,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> WorkflowExecutionResponse:
    return service.start_order_to_procurement(db, ctx, payload)


@router.get("/api/v1/workflows/executions", response_model=list[WorkflowExecutionResponse])
def list_workflow_executions(
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[WorkflowExecutionResponse]:
    return service.list_executions(db, ctx)


@router.get(
    "/api/v1/workflows/executions/{execution_id}",
    response_model=WorkflowExecutionResponse,
)
def get_workflow_execution(
    execution_id: uuid.UUID,
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> WorkflowExecutionResponse:
    return service.get_execution(db, ctx, execution_id)


@router.post(
    "/api/v1/workflows/executions/{execution_id}/approve",
    response_model=WorkflowExecutionResponse,
)
def approve_workflow(
    execution_id: uuid.UUID,
    payload: ApproveWorkflowRequest,
    ctx: TenantContext = Depends(require_roles(*APPROVER_ROLES)),
    db: Session = Depends(get_db),
) -> WorkflowExecutionResponse:
    return service.approve_or_reject_workflow(db, ctx, execution_id, payload)


@router.post(
    "/api/v1/workflows/executions/{execution_id}/reconcile",
    response_model=WorkflowExecutionResponse,
)
def reconcile_workflow(
    execution_id: uuid.UUID,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> WorkflowExecutionResponse:
    return service.reconcile_uncertain_workflow(db, ctx, execution_id)


@router.post(
    "/api/v1/workflows/executions/{execution_id}/compensate",
    response_model=WorkflowExecutionResponse,
)
def compensate_workflow(
    execution_id: uuid.UUID,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> WorkflowExecutionResponse:
    return service.compensate_workflow(db, ctx, execution_id)
