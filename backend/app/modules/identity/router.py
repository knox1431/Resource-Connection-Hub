from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Request, Response, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.core.errors import ForbiddenError
from app.core.security import ADMIN_ROLES, TenantContext, get_tenant_context, require_roles
from app.modules.identity import service
from app.modules.identity.schemas import (
    AddMembershipRequest,
    AuthTokenResponse,
    CreateOrganizationRequest,
    LoginRequest,
    LogoutResponse,
    MembershipResponse,
    MeResponse,
    OrganizationResponse,
    RefreshRequest,
    RegisterRequest,
)

router = APIRouter(tags=["Identity & Multi-Tenant Access"])

REFRESH_COOKIE_NAME = "rch_refresh_token"
REFRESH_COOKIE_PATH = "/api/v1/auth"


def _set_refresh_cookie(response: Response, raw_refresh: str) -> None:
    settings = get_settings()
    is_prod = (settings.rch_env or "").strip().lower() not in {"development", "test", "local"}
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=raw_refresh,
        httponly=True,
        secure=is_prod,
        samesite="lax",
        path=REFRESH_COOKIE_PATH,
        max_age=settings.rch_refresh_token_expire_days * 86400,
    )


def _clear_refresh_cookie(response: Response) -> None:
    settings = get_settings()
    is_prod = (settings.rch_env or "").strip().lower() not in {"development", "test", "local"}
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=is_prod,
        samesite="lax",
    )


def _validate_cookie_csrf(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin:
        settings = get_settings()
        if origin not in settings.cors_origins_list:
            raise ForbiddenError("Cross-origin refresh request rejected.")


@router.post("/api/v1/auth/register", response_model=AuthTokenResponse, status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    auth_res, raw_refresh = service.register_user_and_org(db, payload)
    _set_refresh_cookie(response, raw_refresh)
    return auth_res


@router.post("/api/v1/auth/login", response_model=AuthTokenResponse)
def login(
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    auth_res, raw_refresh = service.login_user(db, payload)
    _set_refresh_cookie(response, raw_refresh)
    return auth_res


@router.post("/api/v1/auth/refresh", response_model=AuthTokenResponse)
def refresh_token(
    request: Request,
    response: Response,
    payload: RefreshRequest | None = None,
    x_organization_id: str | None = Header(default=None, alias="X-Organization-ID"),
    db: Session = Depends(get_db),
) -> AuthTokenResponse:
    cookie_token = request.cookies.get(REFRESH_COOKIE_NAME)
    body_token = payload.refresh_token if payload else None
    if cookie_token and not body_token:
        _validate_cookie_csrf(request)
    raw_refresh = body_token or cookie_token
    client_host = request.client.host if request.client else "unknown"
    try:
        auth_res, new_refresh = service.refresh_user_session(
            db,
            raw_refresh,
            client_key=client_host,
            requested_org_id=x_organization_id,
        )
    except Exception:
        _clear_refresh_cookie(response)
        raise
    _set_refresh_cookie(response, new_refresh)
    return auth_res


@router.post("/api/v1/auth/logout", response_model=LogoutResponse)
def logout(
    request: Request,
    response: Response,
    payload: RefreshRequest | None = None,
    db: Session = Depends(get_db),
) -> LogoutResponse:
    cookie_token = request.cookies.get(REFRESH_COOKIE_NAME)
    body_token = payload.refresh_token if payload else None
    if cookie_token and not body_token:
        _validate_cookie_csrf(request)
    service.logout_user_session(db, body_token or cookie_token)
    _clear_refresh_cookie(response)
    return LogoutResponse(ok=True)


@router.get("/api/v1/auth/me", response_model=MeResponse)
def me(
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> MeResponse:
    return service.get_me(db, ctx)


@router.post(
    "/api/v1/organizations",
    response_model=OrganizationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_org(
    payload: CreateOrganizationRequest,
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> OrganizationResponse:
    return service.create_organization(db, ctx, payload)


@router.get("/api/v1/memberships", response_model=list[MembershipResponse])
def get_memberships(
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> list[MembershipResponse]:
    return service.list_memberships(db, ctx)


@router.post(
    "/api/v1/memberships",
    response_model=MembershipResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_membership(
    payload: AddMembershipRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> MembershipResponse:
    return service.add_membership(db, ctx, payload)
