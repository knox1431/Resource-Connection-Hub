"""Step 1 Portal Separation Security Tests: JWT Audiences, Host-Only Cookies, CORS & CSRF."""
from __future__ import annotations

import uuid

from cryptography.fernet import Fernet
import jwt
import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from app.core.security import create_access_token
from scripts.provision_platform_admin import provision_platform_admin
from tests.conftest import auth_headers, register_tenant


def test_strict_jwt_audience_isolation_between_tenant_and_super_admin(client: TestClient):
    settings = get_settings()
    tenant = register_tenant(
        client,
        org_name="Audience Isolation Org",
        email=f"tenant_aud_{uuid.uuid4().hex[:6]}@example.com",
    )
    tenant_token = tenant["access_token"]
    tenant_claims = jwt.decode(
        tenant_token,
        settings.rch_jwt_secret,
        algorithms=["HS256"],
        audience=settings.rch_jwt_audience_tenant,
    )
    assert tenant_claims["aud"] == "rch-tenant-portal"

    # Provision a platform admin
    admin_email = f"admin_aud_{uuid.uuid4().hex[:6]}@oswarteck.com"
    admin_pw = "OswarPortal#2026"
    provision_platform_admin(email=admin_email, password=admin_pw, full_name="Portal Admin")

    sa_login = client.post(
        "/api/v1/super-admin/auth/login",
        json={"email": admin_email, "password": admin_pw},
    )
    assert sa_login.status_code == 200, sa_login.text
    admin_token = sa_login.json()["access_token"]
    admin_claims = jwt.decode(
        admin_token,
        settings.rch_jwt_secret,
        algorithms=["HS256"],
        audience=settings.rch_jwt_audience_admin,
    )
    assert admin_claims["aud"] == "rch-super-admin"

    # 1. Tenant token rejected (401) by Super Admin APIs
    for path in (
        "/api/v1/super-admin/auth/me",
        "/api/v1/super-admin/overview",
        "/api/v1/super-admin/tenants",
    ):
        assert client.get(path, headers=auth_headers(tenant_token)).status_code == 401

    # 2. Super Admin token rejected (401) by Tenant APIs
    for path in (
        "/api/v1/auth/me",
        "/api/v1/connections",
        "/api/v1/canonical/products",
    ):
        assert client.get(path, headers=auth_headers(admin_token)).status_code == 401

    # 3. Legacy shared-audience ("rch-api") token rejected by BOTH portals
    legacy_token = create_access_token(
        user_id=uuid.UUID(tenant["user"]["id"]),
        email=tenant["user"]["email"],
        default_organization_id=uuid.UUID(tenant["active_organization"]["id"]),
        audience="rch-api",
    )
    assert client.get("/api/v1/auth/me", headers=auth_headers(legacy_token)).status_code == 401
    assert (
        client.get("/api/v1/super-admin/auth/me", headers=auth_headers(legacy_token)).status_code
        == 401
    )

    # 4. Super Admin token works on Super Admin endpoints
    me_resp = client.get("/api/v1/super-admin/auth/me", headers=auth_headers(admin_token))
    assert me_resp.status_code == 200
    assert me_resp.json()["is_platform_admin"] is True


def test_tenant_owner_rejected_403_on_super_admin_login_and_forged_admin_aud_403(
    client: TestClient,
):
    email = f"owner_no_sa_{uuid.uuid4().hex[:6]}@example.com"
    tenant = register_tenant(client, org_name="Owner Only Org", email=email, password="StrongPassword123!")

    # Tenant owner cannot log into Super Admin portal -> 403
    login_resp = client.post(
        "/api/v1/super-admin/auth/login",
        json={"email": email, "password": "StrongPassword123!"},
    )
    assert login_resp.status_code == 403

    # Even if a token with admin audience were minted for a non-admin user, get_platform_admin_context rejects with 403
    forged_admin_aud = create_access_token(
        user_id=uuid.UUID(tenant["user"]["id"]),
        email=email,
        default_organization_id=None,
        audience=get_settings().rch_jwt_audience_admin,
    )
    assert (
        client.get("/api/v1/super-admin/overview", headers=auth_headers(forged_admin_aud)).status_code
        == 403
    )


def test_super_admin_refresh_cookie_isolation_rotation_reuse_detection_and_logout(
    client: TestClient,
):
    admin_email = f"admin_cookie_{uuid.uuid4().hex[:6]}@oswarteck.com"
    admin_pw = "OswarCookie#2026"
    provision_platform_admin(email=admin_email, password=admin_pw)

    login_resp = client.post(
        "/api/v1/super-admin/auth/login",
        json={"email": admin_email, "password": admin_pw},
    )
    assert login_resp.status_code == 200

    set_cookie = login_resp.headers.get("set-cookie", "")
    assert "rch_admin_refresh_token=" in set_cookie
    assert "Path=/api/v1/super-admin/auth" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "Domain=" not in set_cookie  # Host-only cookie

    admin_refresh_1 = client.cookies.get("rch_admin_refresh_token")
    assert admin_refresh_1

    # Tenant refresh endpoint cannot use admin refresh cookie
    tenant_refresh_attempt = client.post(
        "/api/v1/auth/refresh",
        cookies={"rch_refresh_token": admin_refresh_1},
    )
    assert tenant_refresh_attempt.status_code == 401

    # CSRF Origin check rejects unknown origin
    bad_origin = client.post(
        "/api/v1/super-admin/auth/refresh",
        headers={"Origin": "https://evil.example.com"},
    )
    assert bad_origin.status_code == 403

    # Valid refresh rotates token
    rot_resp = client.post(
        "/api/v1/super-admin/auth/refresh",
        headers={"Origin": "http://localhost:3001"},
    )
    assert rot_resp.status_code == 200, rot_resp.text
    admin_refresh_2 = client.cookies.get("rch_admin_refresh_token")
    assert admin_refresh_2 and admin_refresh_2 != admin_refresh_1

    # Reusing rotated token revokes entire session family
    reuse_resp = client.post(
        "/api/v1/super-admin/auth/refresh",
        cookies={"rch_admin_refresh_token": admin_refresh_1},
    )
    assert reuse_resp.status_code == 401

    after_reuse = client.post(
        "/api/v1/super-admin/auth/refresh",
        cookies={"rch_admin_refresh_token": admin_refresh_2},
    )
    assert after_reuse.status_code == 401

    # Fresh login + logout revokes & clears cookie
    login2 = client.post(
        "/api/v1/super-admin/auth/login",
        json={"email": admin_email, "password": admin_pw},
    )
    assert login2.status_code == 200
    active_refresh = client.cookies.get("rch_admin_refresh_token")

    logout_resp = client.post("/api/v1/super-admin/auth/logout")
    assert logout_resp.status_code == 200
    assert (
        client.post(
            "/api/v1/super-admin/auth/refresh",
            cookies={"rch_admin_refresh_token": active_refresh},
        ).status_code
        == 401
    )


def test_production_cors_and_audience_configuration_validation():
    prod_settings = Settings(
        RCH_ENV="production",
        RCH_JWT_SECRET="a-very-strong-production-secret-at-least-32-bytes",
        RCH_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"),
        RCH_CORS_ORIGINS="https://app.rch.com,https://admin.rch.com",
        _env_file=None,
    )
    assert prod_settings.cors_origins_list == [
        "https://app.rch.com",
        "https://admin.rch.com",
    ]
    assert prod_settings.rch_jwt_audience_tenant == "rch-tenant-portal"
    assert prod_settings.rch_jwt_audience_admin == "rch-super-admin"
    assert not Settings(
        RCH_ENV="production",
        RCH_JWT_SECRET="a-very-strong-production-secret-at-least-32-bytes",
        RCH_ENCRYPTION_KEY=Fernet.generate_key().decode("ascii"),
        RCH_ALLOW_LOOPBACK_TEST_PROVIDER=True,
        RCH_CORS_ORIGINS="https://app.rch.com,https://admin.rch.com",
        _env_file=None,
    ).allowed_test_hosts_set

    with pytest.raises(ValueError, match="wildcards and localhost"):
        Settings(
            RCH_ENV="production",
            RCH_JWT_SECRET="a-very-strong-production-secret-at-least-32-bytes",
            RCH_CORS_ORIGINS="http://localhost:3000",
            _env_file=None,
        )

    with pytest.raises(ValueError, match="Shared audience 'rch-api'"):
        Settings(
            RCH_ENV="development",
            RCH_JWT_AUDIENCE_TENANT="rch-api",
            _env_file=None,
        )
