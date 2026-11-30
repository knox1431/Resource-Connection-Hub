from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import ADMIN_ROLES, TenantContext, get_tenant_context, require_roles
from app.modules.connector_registry import service
from app.modules.connector_registry.schemas import (
    ConnectorManifestResponse,
    ManifestStatus,
    RegisterConnectorManifestRequest,
    UpdateManifestStatusRequest,
)

router = APIRouter(tags=["Connector Registry"])


@router.post(
    "/api/v1/connectors",
    response_model=ConnectorManifestResponse,
    status_code=status.HTTP_201_CREATED,
)
def register_connector(
    payload: RegisterConnectorManifestRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> ConnectorManifestResponse:
    return service.register_manifest(db, ctx, payload)


@router.get("/api/v1/connectors", response_model=list[ConnectorManifestResponse])
def list_connectors(
    connector_key: str | None = Query(default=None),
    status_filter: ManifestStatus | None = Query(default=None, alias="status"),
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[ConnectorManifestResponse]:
    return service.list_manifests(db, ctx, connector_key=connector_key, status_filter=status_filter)


@router.get("/api/v1/connectors/{manifest_id}", response_model=ConnectorManifestResponse)
def get_connector(
    manifest_id: uuid.UUID,
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> ConnectorManifestResponse:
    return service.get_manifest(db, ctx, manifest_id)


@router.patch(
    "/api/v1/connectors/{manifest_id}/status",
    response_model=ConnectorManifestResponse,
)
def set_connector_status(
    manifest_id: uuid.UUID,
    payload: UpdateManifestStatusRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> ConnectorManifestResponse:
    return service.update_manifest_status(db, ctx, manifest_id, payload.status)
