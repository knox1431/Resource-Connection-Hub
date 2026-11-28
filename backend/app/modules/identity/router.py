from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import ADMIN_ROLES, TenantContext, get_tenant_context, require_roles
from app.modules.identity import service
from app.modules.identity.schemas import (
    AddMembershipRequest,
    AuthTokenResponse,
    CreateOrganizationRequest,
    LoginRequest,
    MembershipResponse,
    MeResponse,
    OrganizationResponse,
    RegisterRequest,
)

router = APIRouter(tags=["Identity & Multi-Tenant Access"])


@router.post("/api/v1/auth/register", response_model=AuthTokenResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)) -> AuthTokenResponse:
    return service.register_user_and_org(db, payload)


@router.post("/api/v1/auth/login", response_model=AuthTokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> AuthTokenResponse:
    return service.login_user(db, payload)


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
