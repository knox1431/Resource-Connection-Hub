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
from app.modules.integration_engine import service
from app.modules.integration_engine.schemas import (
    ConnectionResponse,
    CreateConnectionRequest,
    CreateIntegrationDefinitionRequest,
    ExecuteRequestInput,
    ExecuteRequestResponse,
    ImportOpenAPIRequest,
    IntegrationDefinitionResponse,
)

router = APIRouter(tags=["Connections & Generic Integration Engine"])


@router.post(
    "/api/v1/connections",
    response_model=ConnectionResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_connection(
    payload: CreateConnectionRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> ConnectionResponse:
    return service.create_connection(db, ctx, payload)


@router.get("/api/v1/connections", response_model=list[ConnectionResponse])
def list_connections(
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[ConnectionResponse]:
    return service.list_connections(db, ctx)


@router.get("/api/v1/connections/{connection_id}", response_model=ConnectionResponse)
def get_connection(
    connection_id: uuid.UUID,
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> ConnectionResponse:
    return service.get_connection(db, ctx, connection_id)


@router.post(
    "/api/v1/connections/{connection_id}/definitions",
    response_model=IntegrationDefinitionResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_definition(
    connection_id: uuid.UUID,
    payload: CreateIntegrationDefinitionRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> IntegrationDefinitionResponse:
    return service.create_definition(db, ctx, connection_id, payload)


@router.post(
    "/api/v1/connections/{connection_id}/definitions/import-openapi",
    response_model=IntegrationDefinitionResponse,
    status_code=status.HTTP_201_CREATED,
)
def import_openapi(
    connection_id: uuid.UUID,
    payload: ImportOpenAPIRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> IntegrationDefinitionResponse:
    return service.import_openapi_definition(db, ctx, connection_id, payload)


@router.get(
    "/api/v1/connections/{connection_id}/definitions",
    response_model=list[IntegrationDefinitionResponse],
)
def list_definitions(
    connection_id: uuid.UUID,
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[IntegrationDefinitionResponse]:
    return service.list_definitions(db, ctx, connection_id)


@router.post(
    "/api/v1/connections/{connection_id}/definitions/{definition_id}/activate",
    response_model=IntegrationDefinitionResponse,
)
def activate_definition(
    connection_id: uuid.UUID,
    definition_id: uuid.UUID,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> IntegrationDefinitionResponse:
    return service.activate_definition(db, ctx, connection_id, definition_id)


@router.post(
    "/api/v1/connections/{connection_id}/execute",
    response_model=ExecuteRequestResponse,
)
def execute_request(
    connection_id: uuid.UUID,
    payload: ExecuteRequestInput,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> ExecuteRequestResponse:
    return service.execute_connection_request(db, ctx, connection_id, payload)
