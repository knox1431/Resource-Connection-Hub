from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import (
    ADMIN_ROLES,
    APPROVER_ROLES,
    OPERATOR_ROLES,
    TenantContext,
    get_tenant_context,
    require_roles,
)
from app.modules.ownership import service
from app.modules.ownership.schemas import (
    EvaluateUpdateRequest,
    EvaluateUpdateResponse,
    OwnershipConflictResponse,
    OwnershipPolicyResponse,
    ResolveConflictRequest,
    UpsertOwnershipPolicyRequest,
)

router = APIRouter(tags=["Ownership & Conflict Engine"])


@router.put("/api/v1/ownership/policies", response_model=OwnershipPolicyResponse)
def upsert_ownership_policy(
    payload: UpsertOwnershipPolicyRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> OwnershipPolicyResponse:
    return service.upsert_policy(db, ctx, payload)


@router.get("/api/v1/ownership/policies", response_model=list[OwnershipPolicyResponse])
def get_ownership_policies(
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[OwnershipPolicyResponse]:
    return service.list_policies(db, ctx)


@router.post("/api/v1/ownership/evaluate", response_model=EvaluateUpdateResponse)
def evaluate_update(
    payload: EvaluateUpdateRequest,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> EvaluateUpdateResponse:
    return service.evaluate_field_update(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        req=payload,
    )


@router.get("/api/v1/ownership/conflicts", response_model=list[OwnershipConflictResponse])
def get_conflicts(
    status_filter: str | None = Query(default=None, alias="status"),
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[OwnershipConflictResponse]:
    return service.list_conflicts(db, ctx, status_filter=status_filter)


@router.post(
    "/api/v1/ownership/conflicts/{conflict_id}/resolve",
    response_model=OwnershipConflictResponse,
)
def resolve_conflict(
    conflict_id: uuid.UUID,
    payload: ResolveConflictRequest,
    ctx: TenantContext = Depends(require_roles(*APPROVER_ROLES)),
    db: Session = Depends(get_db),
) -> OwnershipConflictResponse:
    return service.resolve_conflict(db, ctx, conflict_id, payload)
