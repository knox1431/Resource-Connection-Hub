from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import (
    ADMIN_ROLES,
    OPERATOR_ROLES,
    TenantContext,
    get_tenant_context,
    require_roles,
)
from app.modules.capability_discovery import service
from app.modules.capability_discovery.schemas import (
    DiscoveredCapabilityResponse,
    DiscoveryRunResult,
    ExplicitResourceCapabilityInput,
    RunDiscoveryRequest,
)

router = APIRouter(tags=["Capability Discovery"])


@router.post(
    "/api/v1/connections/{connection_id}/discover",
    response_model=DiscoveryRunResult,
)
def discover_capabilities(
    connection_id: uuid.UUID,
    payload: RunDiscoveryRequest | None = None,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> DiscoveryRunResult:
    return service.run_discovery(db, ctx, connection_id, payload or RunDiscoveryRequest())


@router.post(
    "/api/v1/connections/{connection_id}/capabilities/explicit",
    response_model=list[DiscoveredCapabilityResponse],
    status_code=status.HTTP_201_CREATED,
)
def set_explicit_capabilities(
    connection_id: uuid.UUID,
    payload: list[ExplicitResourceCapabilityInput],
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> list[DiscoveredCapabilityResponse]:
    return service.register_explicit_capabilities(db, ctx, connection_id, payload)


@router.get(
    "/api/v1/connections/{connection_id}/capabilities",
    response_model=list[DiscoveredCapabilityResponse],
)
def get_capabilities(
    connection_id: uuid.UUID,
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[DiscoveredCapabilityResponse]:
    return service.list_capabilities(db, ctx, connection_id)
