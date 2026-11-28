from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, ForbiddenError, UnauthorizedError
from app.core.security import MemberRole, TenantContext, create_access_token, hash_password, verify_password
from app.modules.audit.service import record_audit_event
from app.modules.identity.models import Membership, Organization, User
from app.modules.identity.schemas import (
    AddMembershipRequest,
    AuthTokenResponse,
    CreateOrganizationRequest,
    LoginRequest,
    MembershipResponse,
    MeResponse,
    OrganizationResponse,
    RegisterRequest,
    UserResponse,
)


def _list_user_orgs(db: Session, user_id: uuid.UUID) -> list[OrganizationResponse]:
    rows = db.execute(
        select(Organization, Membership.role)
        .join(Membership, Membership.organization_id == Organization.id)
        .where(
            Membership.user_id == user_id,
            Membership.is_active.is_(True),
            Organization.is_active.is_(True),
        )
        .order_by(Organization.created_at.asc())
    ).all()
    return [
        OrganizationResponse(
            id=org.id,
            name=org.name,
            slug=org.slug,
            is_active=org.is_active,
            role=MemberRole(role),
            created_at=org.created_at,
        )
        for org, role in rows
    ]


def register_user_and_org(db: Session, payload: RegisterRequest) -> AuthTokenResponse:
    existing_user = db.execute(
        select(User).where(User.email == payload.email.lower())
    ).scalar_one_or_none()
    if existing_user is not None:
        raise ConflictError("A user with this email already exists.", code="email_already_exists")

    existing_org = db.execute(
        select(Organization).where(Organization.slug == payload.organization_slug.lower())
    ).scalar_one_or_none()
    if existing_org is not None:
        raise ConflictError(
            "An organization with this slug already exists.",
            code="organization_slug_exists",
        )

    org = Organization(name=payload.organization_name, slug=payload.organization_slug.lower())
    user = User(
        email=payload.email.lower(),
        full_name=payload.full_name,
        password_hash=hash_password(payload.password),
    )
    db.add(org)
    db.add(user)
    db.flush()

    membership = Membership(
        organization_id=org.id,
        user_id=user.id,
        role=MemberRole.OWNER.value,
    )
    db.add(membership)
    db.flush()

    record_audit_event(
        db,
        organization_id=org.id,
        actor_user_id=user.id,
        operation="identity.register",
        result="success",
        message="Registered user and initialized organization.",
        details={"email": user.email, "organization_slug": org.slug},
    )
    db.commit()

    orgs = _list_user_orgs(db, user.id)
    token = create_access_token(
        user_id=user.id,
        email=user.email,
        default_organization_id=org.id,
    )
    return AuthTokenResponse(
        access_token=token,
        user=UserResponse(
            id=user.id, email=user.email, full_name=user.full_name, is_active=user.is_active
        ),
        active_organization=orgs[0],
        organizations=orgs,
    )


def login_user(db: Session, payload: LoginRequest) -> AuthTokenResponse:
    user = db.execute(
        select(User).where(User.email == payload.email.lower(), User.is_active.is_(True))
    ).scalar_one_or_none()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise UnauthorizedError("Invalid email or password.")

    orgs = _list_user_orgs(db, user.id)
    if not orgs:
        raise ForbiddenError("User does not belong to any active organization.")

    active_org = orgs[0]
    record_audit_event(
        db,
        organization_id=active_org.id,
        actor_user_id=user.id,
        operation="identity.login",
        result="success",
        message="User signed in.",
        details={"email": user.email},
    )
    db.commit()

    token = create_access_token(
        user_id=user.id,
        email=user.email,
        default_organization_id=active_org.id,
    )
    return AuthTokenResponse(
        access_token=token,
        user=UserResponse(
            id=user.id, email=user.email, full_name=user.full_name, is_active=user.is_active
        ),
        active_organization=active_org,
        organizations=orgs,
    )


def get_me(db: Session, ctx: TenantContext) -> MeResponse:
    user = db.get(User, ctx.user_id)
    if user is None:
        raise UnauthorizedError("User not found.")
    orgs = _list_user_orgs(db, user.id)
    active = next((o for o in orgs if o.id == ctx.organization_id), None)
    if active is None:
        raise ForbiddenError("Active organization membership not found.")
    return MeResponse(
        user=UserResponse(
            id=user.id, email=user.email, full_name=user.full_name, is_active=user.is_active
        ),
        active_organization=active,
        organizations=orgs,
    )


def create_organization(
    db: Session, ctx: TenantContext, payload: CreateOrganizationRequest
) -> OrganizationResponse:
    existing_org = db.execute(
        select(Organization).where(Organization.slug == payload.slug.lower())
    ).scalar_one_or_none()
    if existing_org is not None:
        raise ConflictError(
            "An organization with this slug already exists.",
            code="organization_slug_exists",
        )
    org = Organization(name=payload.name, slug=payload.slug.lower())
    db.add(org)
    db.flush()
    membership = Membership(
        organization_id=org.id,
        user_id=ctx.user_id,
        role=MemberRole.OWNER.value,
    )
    db.add(membership)
    record_audit_event(
        db,
        organization_id=org.id,
        actor_user_id=ctx.user_id,
        operation="identity.organization.create",
        result="success",
        message="Created organization.",
        details={"slug": org.slug},
    )
    db.commit()
    return OrganizationResponse(
        id=org.id,
        name=org.name,
        slug=org.slug,
        is_active=org.is_active,
        role=MemberRole.OWNER,
        created_at=org.created_at,
    )


def list_memberships(db: Session, ctx: TenantContext) -> list[MembershipResponse]:
    rows = db.execute(
        select(Membership, User)
        .join(User, User.id == Membership.user_id)
        .where(Membership.organization_id == ctx.organization_id)
        .order_by(Membership.created_at.asc())
    ).all()
    return [
        MembershipResponse(
            id=m.id,
            organization_id=m.organization_id,
            user_id=m.user_id,
            email=u.email,
            full_name=u.full_name,
            role=MemberRole(m.role),
            is_active=m.is_active,
            created_at=m.created_at,
        )
        for m, u in rows
    ]


def add_membership(
    db: Session, ctx: TenantContext, payload: AddMembershipRequest
) -> MembershipResponse:
    user = db.execute(select(User).where(User.email == payload.email.lower())).scalar_one_or_none()
    if user is None:
        if not payload.password:
            raise ConflictError(
                "User does not exist; supply an initial password to create the member.",
                code="password_required_for_new_user",
            )
        user = User(
            email=payload.email.lower(),
            full_name=payload.full_name,
            password_hash=hash_password(payload.password),
        )
        db.add(user)
        db.flush()

    existing = db.execute(
        select(Membership).where(
            Membership.organization_id == ctx.organization_id,
            Membership.user_id == user.id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(
            "User already has a membership in this organization.",
            code="membership_already_exists",
        )

    membership = Membership(
        organization_id=ctx.organization_id,
        user_id=user.id,
        role=payload.role.value,
    )
    db.add(membership)
    db.flush()

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        operation="identity.membership.add",
        result="success",
        message="Added organization member.",
        details={"member_email": user.email, "role": payload.role.value},
    )
    db.commit()

    return MembershipResponse(
        id=membership.id,
        organization_id=membership.organization_id,
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=MemberRole(membership.role),
        is_active=membership.is_active,
        created_at=membership.created_at,
    )
