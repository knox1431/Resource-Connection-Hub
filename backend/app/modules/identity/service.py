from __future__ import annotations

import uuid

import jwt
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import utcnow
from app.core.errors import ConflictError, ForbiddenError, RCHError, UnauthorizedError
from app.core.messaging import get_redis_client
from app.core.security import (
    MemberRole,
    PlatformAdminContext,
    TenantContext,
    create_access_token,
    create_refresh_token,
    decode_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_password,
    verify_refresh_token_hash,
)
from app.modules.audit.service import record_audit_event
from app.modules.identity.models import Membership, Organization, User, UserRefreshToken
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


def _issue_refresh_token_record(
    db: Session,
    *,
    user: User,
    default_organization_id: uuid.UUID | None = None,
    family_id: uuid.UUID | None = None,
    audience: str | None = None,
) -> tuple[str, str]:
    fam = family_id or uuid.uuid4()
    raw_refresh, token_jti, expires_at = create_refresh_token(
        user_id=user.id,
        email=user.email,
        default_organization_id=default_organization_id,
        family_id=fam,
        audience=audience,
    )
    row = UserRefreshToken(
        user_id=user.id,
        family_id=fam,
        jti=token_jti,
        token_hash=hash_refresh_token(raw_refresh),
        expires_at=expires_at,
    )
    db.add(row)
    return raw_refresh, token_jti


def _enforce_refresh_rate_limit(client_key: str) -> None:
    settings = get_settings()
    limit = max(1, settings.rch_refresh_rate_limit_rpm)
    try:
        client = get_redis_client()
        bucket = int(utcnow().timestamp() // 60)
        key = f"rch:auth:refresh_rl:{client_key}:{bucket}"
        count = client.incr(key)
        if count == 1:
            client.expire(key, 65)
        if count > limit:
            raise RCHError(
                status_code=429,
                error_category="rate_limited",
                code="refresh_rate_limited",
                message="Too many token refresh attempts. Please wait a moment and try again.",
            )
    except RCHError:
        raise
    except Exception:
        # Fail open if Redis is unavailable (e.g. unit tests without Redis)
        return


def register_user_and_org(
    db: Session, payload: RegisterRequest
) -> tuple[AuthTokenResponse, str]:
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
    raw_refresh, _ = _issue_refresh_token_record(
        db, user=user, default_organization_id=org.id
    )
    db.commit()
    return (
        AuthTokenResponse(
            access_token=token,
            user=UserResponse(
                id=user.id,
                email=user.email,
                full_name=user.full_name,
                is_active=user.is_active,
                is_platform_admin=user.is_platform_admin,
            ),
            active_organization=orgs[0],
            organizations=orgs,
        ),
        raw_refresh,
    )


def login_user(db: Session, payload: LoginRequest) -> tuple[AuthTokenResponse, str]:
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

    token = create_access_token(
        user_id=user.id,
        email=user.email,
        default_organization_id=active_org.id,
    )
    raw_refresh, _ = _issue_refresh_token_record(
        db, user=user, default_organization_id=active_org.id
    )
    db.commit()
    return (
        AuthTokenResponse(
            access_token=token,
            user=UserResponse(
                id=user.id,
                email=user.email,
                full_name=user.full_name,
                is_active=user.is_active,
                is_platform_admin=user.is_platform_admin,
            ),
            active_organization=active_org,
            organizations=orgs,
        ),
        raw_refresh,
    )


def refresh_user_session(
    db: Session,
    raw_refresh_token: str | None,
    *,
    client_key: str = "unknown",
    requested_org_id: str | None = None,
) -> tuple[AuthTokenResponse, str]:
    _enforce_refresh_rate_limit(client_key)
    if not raw_refresh_token or not raw_refresh_token.strip():
        raise UnauthorizedError("Refresh token is required.")

    claims = decode_refresh_token(raw_refresh_token)
    try:
        user_id = uuid.UUID(claims["sub"])
        token_org_id = uuid.UUID(claims["org_id"])
        family_id = uuid.UUID(claims["family_id"])
        jti = str(claims["jti"])
    except (KeyError, ValueError) as exc:
        raise UnauthorizedError("Malformed refresh token claims.") from exc

    stored = db.execute(
        select(UserRefreshToken)
        .where(UserRefreshToken.jti == jti)
        .with_for_update()
    ).scalar_one_or_none()

    if stored is None or not verify_refresh_token_hash(raw_refresh_token, stored.token_hash):
        raise UnauthorizedError("Invalid refresh token.")

    if stored.user_id != user_id or stored.family_id != family_id:
        raise UnauthorizedError("Refresh token does not match session owner.")

    now = utcnow()
    if stored.revoked_at is not None:
        if stored.revoked_reason == "rotated":
            # Reuse detected: revoke entire session family atomically
            db.execute(
                update(UserRefreshToken)
                .where(
                    UserRefreshToken.family_id == stored.family_id,
                    UserRefreshToken.revoked_at.is_(None),
                )
                .values(revoked_at=now, revoked_reason="reuse_detected")
            )
            record_audit_event(
                db,
                organization_id=token_org_id,
                actor_user_id=user_id,
                operation="identity.refresh.reuse_detected",
                result="error",
                error_category="authentication_error",
                message="Refresh token reuse detected; revoked session family.",
                details={"family_id": str(stored.family_id)},
            )
            db.commit()
        raise UnauthorizedError("Refresh session has been revoked.")

    if stored.expires_at <= now:
        stored.revoked_at = now
        stored.revoked_reason = "expired"
        db.commit()
        raise UnauthorizedError("Refresh token has expired.")

    user = db.execute(
        select(User).where(User.id == user_id, User.is_active.is_(True))
    ).scalar_one_or_none()
    if user is None:
        raise UnauthorizedError("Authenticated user account is not active.")

    orgs = _list_user_orgs(db, user.id)
    if not orgs:
        raise ForbiddenError("User does not belong to any active organization.")

    active_org = orgs[0]
    if requested_org_id:
        try:
            req_uuid = uuid.UUID(requested_org_id)
            matched = next((o for o in orgs if o.id == req_uuid), None)
            if matched is None:
                raise ForbiddenError(
                    "You do not have an active membership in the requested organization."
                )
            active_org = matched
        except ValueError:
            pass
    else:
        matched = next((o for o in orgs if o.id == token_org_id), None)
        if matched is not None:
            active_org = matched

    new_refresh, new_jti = _issue_refresh_token_record(
        db,
        user=user,
        default_organization_id=active_org.id,
        family_id=stored.family_id,
    )
    stored.revoked_at = now
    stored.revoked_reason = "rotated"
    stored.replaced_by_jti = new_jti

    new_access = create_access_token(
        user_id=user.id,
        email=user.email,
        default_organization_id=active_org.id,
    )
    db.commit()

    return (
        AuthTokenResponse(
            access_token=new_access,
            user=UserResponse(
                id=user.id,
                email=user.email,
                full_name=user.full_name,
                is_active=user.is_active,
                is_platform_admin=user.is_platform_admin,
            ),
            active_organization=active_org,
            organizations=orgs,
        ),
        new_refresh,
    )


def logout_user_session(
    db: Session,
    raw_refresh_token: str | None,
    *,
    expected_audience: str | None = None,
) -> None:
    if not raw_refresh_token or not raw_refresh_token.strip():
        return
    settings = get_settings()
    resolved_audience = expected_audience or settings.rch_jwt_audience_tenant
    try:
        claims = jwt.decode(
            raw_refresh_token,
            settings.rch_jwt_secret,
            algorithms=["HS256"],
            issuer=settings.rch_jwt_issuer,
            audience=resolved_audience,
            options={"verify_exp": False},
        )
        if claims.get("token_type") != "refresh":
            return
        family_id = uuid.UUID(claims["family_id"])
    except Exception:
        return

    now = utcnow()
    db.execute(
        update(UserRefreshToken)
        .where(
            UserRefreshToken.family_id == family_id,
            UserRefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=now, revoked_reason="logout")
    )
    db.commit()


def login_super_admin(db: Session, payload: LoginRequest) -> tuple[dict, str]:
    settings = get_settings()
    user = db.execute(
        select(User).where(User.email == payload.email.lower(), User.is_active.is_(True))
    ).scalar_one_or_none()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise UnauthorizedError("Invalid email or password.")
    if not user.is_platform_admin:
        raise ForbiddenError("Platform administrator privileges are required.")

    token = create_access_token(
        user_id=user.id,
        email=user.email,
        default_organization_id=None,
        audience=settings.rch_jwt_audience_admin,
    )
    raw_refresh, _ = _issue_refresh_token_record(
        db,
        user=user,
        default_organization_id=None,
        audience=settings.rch_jwt_audience_admin,
    )
    db.commit()
    return (
        {
            "access_token": token,
            "token_type": "bearer",
            "user": UserResponse(
                id=user.id,
                email=user.email,
                full_name=user.full_name,
                is_active=user.is_active,
                is_platform_admin=user.is_platform_admin,
            ),
        },
        raw_refresh,
    )


def refresh_super_admin_session(
    db: Session,
    raw_refresh_token: str | None,
    *,
    client_key: str = "unknown",
) -> tuple[dict, str]:
    settings = get_settings()
    _enforce_refresh_rate_limit(f"admin:{client_key}")
    if not raw_refresh_token or not raw_refresh_token.strip():
        raise UnauthorizedError("Refresh token is required.")

    claims = decode_refresh_token(
        raw_refresh_token,
        expected_audience=settings.rch_jwt_audience_admin,
    )
    try:
        user_id = uuid.UUID(claims["sub"])
        family_id = uuid.UUID(claims["family_id"])
        jti = str(claims["jti"])
    except (KeyError, ValueError) as exc:
        raise UnauthorizedError("Malformed refresh token claims.") from exc

    stored = db.execute(
        select(UserRefreshToken)
        .where(UserRefreshToken.jti == jti)
        .with_for_update()
    ).scalar_one_or_none()

    if stored is None or not verify_refresh_token_hash(raw_refresh_token, stored.token_hash):
        raise UnauthorizedError("Invalid refresh token.")

    if stored.user_id != user_id or stored.family_id != family_id:
        raise UnauthorizedError("Refresh token does not match session owner.")

    now = utcnow()
    if stored.revoked_at is not None:
        if stored.revoked_reason == "rotated":
            db.execute(
                update(UserRefreshToken)
                .where(
                    UserRefreshToken.family_id == stored.family_id,
                    UserRefreshToken.revoked_at.is_(None),
                )
                .values(revoked_at=now, revoked_reason="reuse_detected")
            )
            db.commit()
        raise UnauthorizedError("Refresh session has been revoked.")

    if stored.expires_at <= now:
        stored.revoked_at = now
        stored.revoked_reason = "expired"
        db.commit()
        raise UnauthorizedError("Refresh token has expired.")

    user = db.execute(
        select(User).where(User.id == user_id, User.is_active.is_(True))
    ).scalar_one_or_none()
    if user is None:
        raise UnauthorizedError("Authenticated user account is not active.")
    if not user.is_platform_admin:
        raise ForbiddenError("Platform administrator privileges are required.")

    new_refresh, new_jti = _issue_refresh_token_record(
        db,
        user=user,
        default_organization_id=None,
        family_id=stored.family_id,
        audience=settings.rch_jwt_audience_admin,
    )
    stored.revoked_at = now
    stored.revoked_reason = "rotated"
    stored.replaced_by_jti = new_jti

    new_access = create_access_token(
        user_id=user.id,
        email=user.email,
        default_organization_id=None,
        audience=settings.rch_jwt_audience_admin,
    )
    db.commit()

    return (
        {
            "access_token": new_access,
            "token_type": "bearer",
            "user": UserResponse(
                id=user.id,
                email=user.email,
                full_name=user.full_name,
                is_active=user.is_active,
                is_platform_admin=user.is_platform_admin,
            ),
        },
        new_refresh,
    )


def logout_super_admin_session(db: Session, raw_refresh_token: str | None) -> None:
    settings = get_settings()
    logout_user_session(
        db,
        raw_refresh_token,
        expected_audience=settings.rch_jwt_audience_admin,
    )


def get_super_admin_me(db: Session, ctx: PlatformAdminContext) -> UserResponse:
    user = db.get(User, ctx.user_id)
    if user is None or not user.is_active:
        raise UnauthorizedError("Authenticated user account is not active.")
    if not user.is_platform_admin:
        raise ForbiddenError("Platform administrator privileges are required.")
    return UserResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        is_active=user.is_active,
        is_platform_admin=user.is_platform_admin,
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
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            is_active=user.is_active,
            is_platform_admin=user.is_platform_admin,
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
