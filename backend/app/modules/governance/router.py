from __future__ import annotations

from datetime import datetime
from typing import Any
import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import ADMIN_ROLES, TenantContext, get_tenant_context, require_roles
from app.modules.governance import history_service, service
from app.modules.governance.schemas import (
    CollectedDataPageResponse,
    CreateDeletionRequestPayload,
    DeletionRequestResponse,
    GovernancePolicyResponse,
    GovernedDeleteRequest,
    GovernedExportRequest,
    HistoricalBusinessEventResponse,
    HistoricalCoverageResponse,
    InventorySnapshotResponse,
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


@router.post(
    "/api/v1/governance/deletion-requests",
    response_model=DeletionRequestResponse,
    status_code=status.HTTP_201_CREATED,
)
def submit_deletion_request(
    payload: CreateDeletionRequestPayload,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.create_deletion_request(db, ctx, payload)


@router.get(
    "/api/v1/governance/deletion-requests",
    response_model=list[DeletionRequestResponse],
)
def list_deletion_requests(
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    return service.list_tenant_deletion_requests(db, ctx)


@router.get(
    "/api/v1/governance/deletion-requests/{ticket_id}",
    response_model=DeletionRequestResponse,
)
def get_deletion_request(
    ticket_id: uuid.UUID,
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.get_tenant_deletion_request(db, ctx, ticket_id)


@router.get("/api/v1/governance/collected-data", response_model=CollectedDataPageResponse)
def get_collected_data(
    provider: str | None = Query(default=None),
    connection_id: uuid.UUID | None = Query(default=None),
    resource: str | None = Query(default=None),
    canonical_entity: str | None = Query(default=None),
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    category: str | None = Query(default=None),
    purpose: str | None = Query(default=None),
    quality_status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return history_service.get_collected_data(
        db,
        ctx,
        provider=provider,
        connection_id=connection_id,
        resource=resource,
        canonical_entity=canonical_entity,
        date_from=date_from,
        date_to=date_to,
        category=category,
        purpose=purpose,
        quality_status=quality_status,
        limit=limit,
        offset=offset,
    )


@router.get("/api/v1/governance/coverage", response_model=HistoricalCoverageResponse)
def get_historical_coverage(
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return history_service.get_historical_coverage(db, ctx)


@router.get(
    "/api/v1/governance/historical-events",
    response_model=list[HistoricalBusinessEventResponse],
)
def get_historical_events(
    domain: str | None = Query(default=None),
    quality_status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[Any]:
    return history_service.list_historical_events(
        db, ctx, domain=domain, quality_status=quality_status, limit=limit
    )


@router.get(
    "/api/v1/governance/inventory-snapshots",
    response_model=list[InventorySnapshotResponse],
)
def get_inventory_snapshots(
    product_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[Any]:
    return history_service.list_inventory_snapshots(db, ctx, product_id=product_id, limit=limit)
