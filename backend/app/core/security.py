from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum

import jwt
from fastapi import Depends, Header
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.core.errors import ForbiddenError, UnauthorizedError
from app.core.telemetry import get_correlation_id


class MemberRole(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    OPERATOR = "operator"
    APPROVER = "approver"
    VIEWER = "viewer"


ALL_ROLES: tuple[MemberRole, ...] = (
    MemberRole.OWNER,
    MemberRole.ADMIN,
    MemberRole.OPERATOR,
    MemberRole.APPROVER,
    MemberRole.VIEWER,
)

ADMIN_ROLES: tuple[MemberRole, ...] = (MemberRole.OWNER, MemberRole.ADMIN)
OPERATOR_ROLES: tuple[MemberRole, ...] = (MemberRole.OWNER, MemberRole.ADMIN, MemberRole.OPERATOR)
APPROVER_ROLES: tuple[MemberRole, ...] = (MemberRole.OWNER, MemberRole.ADMIN, MemberRole.APPROVER)


@dataclass(frozen=True)
class TenantContext:
    user_id: uuid.UUID | None
    email: str
    organization_id: uuid.UUID
    role: MemberRole
    correlation_id: str


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${base64.b64encode(salt).decode()}${base64.b64encode(derived).decode()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, n_str, r_str, p_str, salt_b64, digest_b64 = stored_hash.split("$")
        if algo != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_str),
            r=int(r_str),
            p=int(p_str),
            dklen=len(expected),
        )
        return hmac.compare_digest(derived, expected)
    except Exception:
        return False


def create_access_token(
    *,
    user_id: uuid.UUID,
    email: str,
    default_organization_id: uuid.UUID | None = None,
    audience: str | None = None,
) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    resolved_audience = audience or settings.rch_jwt_audience_tenant
    payload = {
        "sub": str(user_id),
        "email": email,
        "iss": settings.rch_jwt_issuer,
        "aud": resolved_audience,
        "jti": str(uuid.uuid4()),
        "token_type": "access",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.rch_access_token_expire_minutes)).timestamp()),
    }
    if default_organization_id is not None:
        payload["org_id"] = str(default_organization_id)
    return jwt.encode(payload, settings.rch_jwt_secret, algorithm="HS256")


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_refresh_token_hash(token: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_refresh_token(token), stored_hash)


def create_refresh_token(
    *,
    user_id: uuid.UUID,
    email: str,
    default_organization_id: uuid.UUID | None = None,
    family_id: uuid.UUID,
    jti: str | None = None,
    audience: str | None = None,
) -> tuple[str, str, datetime]:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    token_jti = jti or str(uuid.uuid4())
    expires_at = now + timedelta(days=settings.rch_refresh_token_expire_days)
    resolved_audience = audience or settings.rch_jwt_audience_tenant
    payload = {
        "sub": str(user_id),
        "email": email,
        "family_id": str(family_id),
        "iss": settings.rch_jwt_issuer,
        "aud": resolved_audience,
        "jti": token_jti,
        "token_type": "refresh",
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    if default_organization_id is not None:
        payload["org_id"] = str(default_organization_id)
    encoded = jwt.encode(payload, settings.rch_jwt_secret, algorithm="HS256")
    return encoded, token_jti, expires_at


def decode_refresh_token(token: str, *, expected_audience: str | None = None) -> dict:
    settings = get_settings()
    resolved_audience = expected_audience or settings.rch_jwt_audience_tenant
    try:
        claims = jwt.decode(
            token,
            settings.rch_jwt_secret,
            algorithms=["HS256"],
            issuer=settings.rch_jwt_issuer,
            audience=resolved_audience,
            options={
                "require": [
                    "sub",
                    "exp",
                    "iat",
                    "iss",
                    "aud",
                    "jti",
                    "token_type",
                    "family_id",
                ],
            },
        )
    except jwt.ExpiredSignatureError as exc:
        raise UnauthorizedError("Refresh token has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise UnauthorizedError("Invalid refresh token.") from exc

    if claims.get("token_type") != "refresh":
        raise UnauthorizedError("Invalid refresh token type.")
    return claims


def decode_access_token(token: str, *, expected_audience: str | None = None) -> dict:
    settings = get_settings()
    resolved_audience = expected_audience or settings.rch_jwt_audience_tenant
    try:
        claims = jwt.decode(
            token,
            settings.rch_jwt_secret,
            algorithms=["HS256"],
            issuer=settings.rch_jwt_issuer,
            audience=resolved_audience,
            options={
                "require": ["sub", "exp", "iat", "iss", "aud", "jti", "token_type"],
            },
        )
    except jwt.ExpiredSignatureError as exc:
        raise UnauthorizedError("Access token has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise UnauthorizedError("Invalid access token.") from exc

    if claims.get("token_type") != "access":
        raise UnauthorizedError("Invalid access token type.")
    return claims


bearer_scheme = HTTPBearer(auto_error=False)


def get_tenant_context(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    x_organization_id: str | None = Header(default=None, alias="X-Organization-ID"),
    db: Session = Depends(get_db),
) -> TenantContext:
    from app.modules.identity.models import Membership, Organization, User

    if credentials is None or not credentials.credentials:
        raise UnauthorizedError("Bearer authentication token is required.")

    settings = get_settings()
    claims = decode_access_token(
        credentials.credentials,
        expected_audience=settings.rch_jwt_audience_tenant,
    )
    try:
        user_id = uuid.UUID(claims["sub"])
        target_org_id = uuid.UUID(x_organization_id) if x_organization_id else uuid.UUID(claims["org_id"])
    except (KeyError, ValueError) as exc:
        raise UnauthorizedError("Malformed authentication or organization identifier.") from exc

    user = db.execute(
        select(User).where(User.id == user_id, User.is_active.is_(True))
    ).scalar_one_or_none()
    if user is None:
        raise UnauthorizedError("Authenticated user account is not active.")

    membership = db.execute(
        select(Membership)
        .join(Organization, Organization.id == Membership.organization_id)
        .where(
            Membership.user_id == user_id,
            Membership.organization_id == target_org_id,
            Membership.is_active.is_(True),
            Organization.is_active.is_(True),
        )
    ).scalar_one_or_none()

    if membership is None:
        raise ForbiddenError(
            "You do not have an active membership in the requested organization."
        )

    return TenantContext(
        user_id=user.id,
        email=user.email,
        organization_id=membership.organization_id,
        role=MemberRole(membership.role),
        correlation_id=get_correlation_id(),
    )


def require_roles(*allowed_roles: MemberRole):
    allowed = set(allowed_roles)

    def _checker(ctx: TenantContext = Depends(get_tenant_context)) -> TenantContext:
        if ctx.role not in allowed:
            raise ForbiddenError(
                f"Role '{ctx.role.value}' is not authorized for this operation. "
                f"Required: {', '.join(sorted(r.value for r in allowed))}."
            )
        return ctx

    return _checker


@dataclass(frozen=True)
class PlatformAdminContext:
    user_id: uuid.UUID
    email: str
    correlation_id: str


def get_platform_admin_context(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> PlatformAdminContext:
    """Dedicated platform-level authorization. Completely independent of tenant roles."""
    from app.modules.identity.models import User

    if credentials is None or not credentials.credentials:
        raise UnauthorizedError("Bearer authentication token is required.")

    settings = get_settings()
    claims = decode_access_token(
        credentials.credentials,
        expected_audience=settings.rch_jwt_audience_admin,
    )
    try:
        user_id = uuid.UUID(claims["sub"])
    except (KeyError, ValueError) as exc:
        raise UnauthorizedError("Malformed authentication identifier.") from exc

    user = db.execute(
        select(User).where(User.id == user_id, User.is_active.is_(True))
    ).scalar_one_or_none()
    if user is None:
        raise UnauthorizedError("Authenticated user account is not active.")
    if not user.is_platform_admin:
        raise ForbiddenError("Platform administrator privileges are required.")

    return PlatformAdminContext(
        user_id=user.id,
        email=user.email,
        correlation_id=get_correlation_id(),
    )
