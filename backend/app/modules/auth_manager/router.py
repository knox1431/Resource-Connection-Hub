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
from app.modules.auth_manager import service
from app.modules.auth_manager.schemas import (
    CredentialSummaryResponse,
    HealthCheckRequest,
    HealthCheckResponse,
    OAuthCallbackRequest,
    OAuthStartRequest,
    OAuthStartResponse,
    StoreCredentialRequest,
)

router = APIRouter(tags=["Authentication Manager"])


@router.post(
    "/api/v1/connections/{connection_id}/credentials",
    response_model=CredentialSummaryResponse,
    status_code=status.HTTP_201_CREATED,
)
def store_credentials(
    connection_id: uuid.UUID,
    payload: StoreCredentialRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> CredentialSummaryResponse:
    return service.store_or_rotate_credentials(db, ctx, connection_id, payload)


@router.get(
    "/api/v1/connections/{connection_id}/credentials",
    response_model=list[CredentialSummaryResponse],
)
def get_credentials(
    connection_id: uuid.UUID,
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[CredentialSummaryResponse]:
    return service.list_credentials(db, ctx, connection_id)


@router.post(
    "/api/v1/connections/{connection_id}/oauth/authorize",
    response_model=OAuthStartResponse,
)
def start_oauth(
    connection_id: uuid.UUID,
    payload: OAuthStartRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> OAuthStartResponse:
    return service.start_oauth_pkce(db, ctx, connection_id, payload)


@router.post(
    "/api/v1/connections/{connection_id}/oauth/callback",
    response_model=CredentialSummaryResponse,
)
def oauth_callback(
    connection_id: uuid.UUID,
    payload: OAuthCallbackRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> CredentialSummaryResponse:
    return service.complete_oauth_pkce_callback(db, ctx, connection_id, payload)


@router.post(
    "/api/v1/connections/{connection_id}/credentials/refresh",
    response_model=CredentialSummaryResponse,
)
def refresh_credential(
    connection_id: uuid.UUID,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> CredentialSummaryResponse:
    return service.refresh_credentials(
        db,
        organization_id=ctx.organization_id,
        connection_id=connection_id,
        actor_user_id=ctx.user_id,
    )


@router.post(
    "/api/v1/connections/{connection_id}/credentials/revoke",
    response_model=CredentialSummaryResponse,
)
def revoke_credential(
    connection_id: uuid.UUID,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> CredentialSummaryResponse:
    return service.revoke_credentials(db, ctx, connection_id)


@router.post(
    "/api/v1/connections/{connection_id}/health-check",
    response_model=HealthCheckResponse,
)
def health_check(
    connection_id: uuid.UUID,
    payload: HealthCheckRequest | None = None,
    ctx: TenantContext = Depends(require_roles(*OPERATOR_ROLES)),
    db: Session = Depends(get_db),
) -> HealthCheckResponse:
    return service.run_connection_health_check(db, ctx, connection_id, payload or HealthCheckRequest())
