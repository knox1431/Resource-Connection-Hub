from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import ADMIN_ROLES, TenantContext, get_tenant_context, require_roles
from app.modules.governance import service
from app.modules.governance.schemas import (
    GovernancePolicyResponse,
    GovernedDeleteRequest,
    GovernedExportRequest,
    UpsertGovernancePolicyRequest,
)

router = APIRouter(tags=["Data Governance"])


@router.put("/api/v1/governance/policies", response_model=GovernancePolicyResponse)
def upsert_policy(
    payload: UpsertGovernancePolicyRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> GovernancePolicyResponse:
    return service.upsert_policy(db, ctx, payload)


@router.get("/api/v1/governance/policies", response_model=list[GovernancePolicyResponse])
def list_policies(
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[GovernancePolicyResponse]:
    return service.list_policies(db, ctx)


@router.post("/api/v1/governance/export")
def export_data(
    payload: GovernedExportRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.export_entity_data(db, ctx, payload)


@router.post("/api/v1/governance/delete-entity")
def delete_entity(
    payload: GovernedDeleteRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.delete_governed_entity(db, ctx, payload)
