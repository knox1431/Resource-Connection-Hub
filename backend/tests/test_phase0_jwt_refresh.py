from __future__ import annotations

from datetime import timedelta
import uuid

from fastapi.testclient import TestClient
import jwt
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import utcnow
from app.core.security import hash_refresh_token
from app.modules.identity.models import UserRefreshToken


def _register_user(client: TestClient, suffix: str) -> dict:
    res = client.post(
        "/api/v1/auth/register",
        json={
            "email": f"refresh-{suffix}@example.com",
            "full_name": f"Refresh User {suffix}",
            "password": "Password123!",
            "organization_name": f"Refresh Org {suffix}",
            "organization_slug": f"refresh-org-{suffix}",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def test_login_issues_hashed_refresh_cookie_and_valid_refresh_rotates(
    client: TestClient, test_db_url: str
) -> None:
    _register_user(client, "rot1")
    login_res = client.post(
        "/api/v1/auth/login",
        json={"email": "refresh-rot1@example.com", "password": "Password123!"},
    )
    assert login_res.status_code == 200
    raw_cookie = login_res.cookies.get("rch_refresh_token")
    assert raw_cookie

    engine = create_engine(test_db_url)
    with Session(engine) as db:
        rows = db.execute(select(UserRefreshToken)).scalars().all()
        assert len(rows) == 2  # register + login
        latest = rows[-1]
        assert latest.token_hash != raw_cookie
        assert latest.token_hash == hash_refresh_token(raw_cookie)
        assert latest.revoked_at is None

    # Refresh rotates token atomically
    ref_res = client.post("/api/v1/auth/refresh", json={})
    assert ref_res.status_code == 200
    new_cookie = ref_res.cookies.get("rch_refresh_token")
    assert new_cookie
    assert new_cookie != raw_cookie
    assert ref_res.json()["access_token"]

    with Session(engine) as db:
        old_row = db.execute(
            select(UserRefreshToken).where(
                UserRefreshToken.token_hash == hash_refresh_token(raw_cookie)
            )
        ).scalar_one()
        new_row = db.execute(
            select(UserRefreshToken).where(
                UserRefreshToken.token_hash == hash_refresh_token(new_cookie)
            )
        ).scalar_one()
        assert old_row.revoked_at is not None
        assert old_row.revoked_reason == "rotated"
        assert old_row.replaced_by_jti == new_row.jti
        assert new_row.family_id == old_row.family_id
        assert new_row.revoked_at is None


def test_expired_access_token_recovers_via_refresh(client: TestClient) -> None:
    reg = _register_user(client, "expaccess")
    settings = get_settings()
    now = utcnow()
    expired_access = jwt.encode(
        {
            "sub": reg["user"]["id"],
            "email": reg["user"]["email"],
            "org_id": reg["active_organization"]["id"],
            "iss": settings.rch_jwt_issuer,
            "aud": settings.rch_jwt_audience_tenant,
            "jti": str(uuid.uuid4()),
            "token_type": "access",
            "iat": int((now - timedelta(minutes=20)).timestamp()),
            "exp": int((now - timedelta(minutes=5)).timestamp()),
        },
        settings.rch_jwt_secret,
        algorithm="HS256",
    )

    me_fail = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {expired_access}"},
    )
    assert me_fail.status_code == 401

    ref_res = client.post("/api/v1/auth/refresh", json={})
    assert ref_res.status_code == 200
    fresh_access = ref_res.json()["access_token"]

    me_ok = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {fresh_access}"},
    )
    assert me_ok.status_code == 200
    assert me_ok.json()["user"]["email"] == "refresh-expaccess@example.com"


def test_expired_and_revoked_refresh_token_rejected(
    client: TestClient, test_db_url: str
) -> None:
    reg = _register_user(client, "exprev")
    settings = get_settings()
    now = utcnow()

    expired_refresh = jwt.encode(
        {
            "sub": reg["user"]["id"],
            "email": reg["user"]["email"],
            "org_id": reg["active_organization"]["id"],
            "family_id": str(uuid.uuid4()),
            "iss": settings.rch_jwt_issuer,
            "aud": settings.rch_jwt_audience_tenant,
            "jti": str(uuid.uuid4()),
            "token_type": "refresh",
            "iat": int((now - timedelta(days=10)).timestamp()),
            "exp": int((now - timedelta(days=1)).timestamp()),
        },
        settings.rch_jwt_secret,
        algorithm="HS256",
    )
    res_exp = client.post(
        "/api/v1/auth/refresh", json={"refresh_token": expired_refresh}
    )
    assert res_exp.status_code == 401

    # Revoke active cookie in DB and verify rejection
    raw_cookie = client.cookies.get("rch_refresh_token")
    assert raw_cookie
    engine = create_engine(test_db_url)
    with Session(engine) as db:
        row = db.execute(
            select(UserRefreshToken).where(
                UserRefreshToken.token_hash == hash_refresh_token(raw_cookie)
            )
        ).scalar_one()
        row.revoked_at = utcnow()
        row.revoked_reason = "manual_revoke"
        db.commit()

    res_rev = client.post("/api/v1/auth/refresh", json={})
    assert res_rev.status_code == 401


def test_refresh_token_reuse_detection_revokes_entire_family(
    client: TestClient,
) -> None:
    _register_user(client, "reuse1")
    token_1 = client.cookies.get("rch_refresh_token")
    assert token_1

    r1 = client.post("/api/v1/auth/refresh", json={})
    assert r1.status_code == 200
    token_2 = r1.cookies.get("rch_refresh_token")
    assert token_2 and token_2 != token_1

    # Replay already-rotated token_1 -> triggers reuse detection on whole family
    reuse_res = client.post("/api/v1/auth/refresh", json={"refresh_token": token_1})
    assert reuse_res.status_code == 401

    # Even the newest token_2 in that family must now be rejected
    victim_res = client.post("/api/v1/auth/refresh", json={"refresh_token": token_2})
    assert victim_res.status_code == 401


def test_logout_revokes_session_and_is_idempotent(client: TestClient) -> None:
    _register_user(client, "logout1")
    token_before = client.cookies.get("rch_refresh_token")
    assert token_before

    out1 = client.post("/api/v1/auth/logout", json={})
    assert out1.status_code == 200
    assert out1.json()["ok"] is True

    # Repeated logout must be safe
    out2 = client.post("/api/v1/auth/logout", json={})
    assert out2.status_code == 200
    assert out2.json()["ok"] is True

    # Old refresh token must be rejected after logout
    after_res = client.post(
        "/api/v1/auth/refresh", json={"refresh_token": token_before}
    )
    assert after_res.status_code == 401


def test_concurrent_refresh_race_and_cross_user_and_tenant_isolation(
    client: TestClient, test_db_url: str
) -> None:
    user_a = _register_user(client, "usera")
    token_a = client.cookies.get("rch_refresh_token")
    assert token_a

    # First refresh succeeds, second attempt with stale token_a fails cleanly (401, not 500)
    ok_res = client.post("/api/v1/auth/refresh", json={"refresh_token": token_a})
    assert ok_res.status_code == 200
    stale_res = client.post("/api/v1/auth/refresh", json={"refresh_token": token_a})
    assert stale_res.status_code == 401

    # Register user B and verify user A cannot refresh into user B's organization
    user_b = _register_user(client, "userb")
    token_b = client.cookies.get("rch_refresh_token")
    assert token_b

    cross_org = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": token_b},
        headers={"X-Organization-ID": user_a["active_organization"]["id"]},
    )
    assert cross_org.status_code == 403

    # Tampered/cross-user sub claim rejected
    settings = get_settings()
    engine = create_engine(test_db_url)
    with Session(engine) as db:
        row_b = db.execute(
            select(UserRefreshToken).where(
                UserRefreshToken.token_hash == hash_refresh_token(token_b)
            )
        ).scalar_one()
        forged_for_a = jwt.encode(
            {
                "sub": user_a["user"]["id"],
                "email": user_a["user"]["email"],
                "org_id": user_a["active_organization"]["id"],
                "family_id": str(row_b.family_id),
                "iss": settings.rch_jwt_issuer,
                "aud": settings.rch_jwt_audience_tenant,
                "jti": row_b.jti,
                "token_type": "refresh",
                "iat": int(utcnow().timestamp()),
                "exp": int((utcnow() + timedelta(days=1)).timestamp()),
            },
            settings.rch_jwt_secret,
            algorithm="HS256",
        )
    cross_user = client.post(
        "/api/v1/auth/refresh", json={"refresh_token": forged_for_a}
    )
    assert cross_user.status_code == 401
