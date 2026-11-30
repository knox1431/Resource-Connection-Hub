from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.core.errors import ForbiddenError
from app.core.security import PlatformAdminContext, get_platform_admin_context
from app.modules.governance import service as governance_service
from app.modules.governance.schemas import (
    ApproveDeletionRequestPayload,
    DeletionRequestResponse,
    RejectDeletionRequestPayload,
)
from app.modules.identity import service as identity_service
from app.modules.identity.schemas import LoginRequest, UserResponse
from app.modules.super_admin import operations, service
from app.modules.super_admin.schemas import (
    PlatformHealthResponse,
    SuperAdminActivityItem,
    SuperAdminAuthResponse,
    SuperAdminOverviewResponse,
    SuperAdminTenantDetailResponse,
    SuperAdminTenantSummary,
)

router = APIRouter(tags=["Platform Super Admin"])

ADMIN_REFRESH_COOKIE_NAME = "rch_admin_refresh_token"
ADMIN_REFRESH_COOKIE_PATH = "/api/v1/super-admin/auth"


def _set_admin_refresh_cookie(response: Response, raw_refresh: str) -> None:
    settings = get_settings()
    is_prod = (settings.rch_env or "").strip().lower() not in {"development", "test", "local"}
    response.set_cookie(
        key=ADMIN_REFRESH_COOKIE_NAME,
        value=raw_refresh,
        httponly=True,
        secure=is_prod,
        samesite="lax",
        path=ADMIN_REFRESH_COOKIE_PATH,
        max_age=settings.rch_refresh_token_expire_days * 86400,
    )


def _clear_admin_refresh_cookie(response: Response) -> None:
    response.delete_cookie(
        key=ADMIN_REFRESH_COOKIE_NAME,
        path=ADMIN_REFRESH_COOKIE_PATH,
        httponly=True,
        samesite="lax",
    )


def _validate_admin_cookie_csrf(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin:
        settings = get_settings()
        if origin not in settings.cors_origins_list:
            raise ForbiddenError("Cross-origin cookie request rejected.")


@router.post("/api/v1/super-admin/auth/login", response_model=SuperAdminAuthResponse)
def super_admin_login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    auth_resp, raw_refresh = identity_service.login_super_admin(db, payload)
    _set_admin_refresh_cookie(response, raw_refresh)
    return auth_resp


@router.post("/api/v1/super-admin/auth/refresh", response_model=SuperAdminAuthResponse)
def super_admin_refresh(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _validate_admin_cookie_csrf(request)
    raw_refresh = request.cookies.get(ADMIN_REFRESH_COOKIE_NAME)
    client_host = request.client.host if request.client else "unknown"
    auth_resp, new_refresh = identity_service.refresh_super_admin_session(
        db,
        raw_refresh,
        client_key=client_host,
    )
    _set_admin_refresh_cookie(response, new_refresh)
    return auth_resp


@router.post("/api/v1/super-admin/auth/logout")
def super_admin_logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    _validate_admin_cookie_csrf(request)
    raw_refresh = request.cookies.get(ADMIN_REFRESH_COOKIE_NAME)
    identity_service.logout_super_admin_session(db, raw_refresh)
    _clear_admin_refresh_cookie(response)
    return {"status": "ok"}


@router.get("/api/v1/super-admin/auth/me", response_model=UserResponse)
def super_admin_me(
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> UserResponse:
    return identity_service.get_super_admin_me(db, ctx)


@router.get("/api/v1/super-admin/overview", response_model=SuperAdminOverviewResponse)
def get_overview(
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.get_super_admin_overview(db)


@router.get("/api/v1/super-admin/health", response_model=PlatformHealthResponse)
def get_health(
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.get_live_infrastructure_health(db)


@router.get("/api/v1/super-admin/tenants", response_model=list[SuperAdminTenantSummary])
def list_tenants(
    search: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    return service.list_tenants(db, search=search, status_filter=status_filter)


@router.get(
    "/api/v1/super-admin/tenants/{organization_id}",
    response_model=SuperAdminTenantDetailResponse,
)
def get_tenant_detail(
    organization_id: uuid.UUID,
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.get_tenant_detail(db, organization_id)


@router.post(
    "/api/v1/super-admin/tenants/{organization_id}/activate",
    response_model=SuperAdminTenantSummary,
)
def activate_tenant(
    organization_id: uuid.UUID,
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.set_tenant_active_status(db, ctx, organization_id, is_active=True)


@router.post(
    "/api/v1/super-admin/tenants/{organization_id}/suspend",
    response_model=SuperAdminTenantSummary,
)
def suspend_tenant(
    organization_id: uuid.UUID,
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.set_tenant_active_status(db, ctx, organization_id, is_active=False)


@router.get("/api/v1/super-admin/activity", response_model=list[SuperAdminActivityItem])
def get_activity(
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    result: str | None = Query(default=None, max_length=32),
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    return service.list_platform_activity(db, limit=limit, offset=offset, result=result)


@router.get(
    "/api/v1/super-admin/deletion-requests",
    response_model=list[DeletionRequestResponse],
)
def list_all_deletion_requests(
    organization_id: uuid.UUID | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    return governance_service.list_all_deletion_requests(
        db, organization_id=organization_id, status_filter=status_filter
    )


@router.get(
    "/api/v1/super-admin/deletion-requests/{ticket_id}",
    response_model=DeletionRequestResponse,
)
def get_deletion_request_detail(
    ticket_id: uuid.UUID,
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return governance_service.get_deletion_request_admin(db, ticket_id)


@router.post(
    "/api/v1/super-admin/deletion-requests/{ticket_id}/approve",
    response_model=DeletionRequestResponse,
)
def approve_deletion_request(
    ticket_id: uuid.UUID,
    payload: ApproveDeletionRequestPayload | None = None,
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return governance_service.approve_and_execute_deletion_request(
        db,
        ctx,
        ticket_id,
        review_notes=payload.review_notes if payload else None,
    )


@router.post(
    "/api/v1/super-admin/deletion-requests/{ticket_id}/reject",
    response_model=DeletionRequestResponse,
)
def reject_deletion_request(
    ticket_id: uuid.UUID,
    payload: RejectDeletionRequestPayload,
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return governance_service.reject_deletion_request(
        db, ctx, ticket_id, reason=payload.reason
    )


@router.post(
    "/api/v1/super-admin/deletion-requests/{ticket_id}/retry",
    response_model=DeletionRequestResponse,
)
def retry_deletion_request(
    ticket_id: uuid.UUID,
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return governance_service.approve_and_execute_deletion_request(
        db, ctx, ticket_id, is_retry=True
    )


@router.get("/api/v1/super-admin/integrations")
def get_integrations(
    offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> list[dict]:
    return operations.list_integrations(db, offset, limit)


@router.get("/api/v1/super-admin/synchronization")
def get_synchronization(
    offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> dict:
    return operations.list_synchronization(db, offset, limit)


@router.get("/api/v1/super-admin/workflows")
def get_workflows(
    offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> list[dict]:
    return operations.list_workflows(db, offset, limit)


@router.get("/api/v1/super-admin/alerts")
def get_incidents(
    offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> list[dict]:
    return operations.list_incidents(db, offset, limit)


@router.post("/api/v1/super-admin/alerts/{event_id}/{action}")
def update_incident(
    event_id: uuid.UUID, action: operations.IncidentAction,
    ctx: PlatformAdminContext = Depends(get_platform_admin_context),
    db: Session = Depends(get_db),
) -> dict:
    return operations.update_incident(db, ctx, event_id, action)
