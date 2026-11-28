from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.core.crypto import decrypt_secret_dict, encrypt_secret_dict
from app.core.database import get_session_factory
from app.core.redaction import REDACTED_VALUE, redact_data
from app.modules.audit.models import AuditEvent
from app.modules.audit.service import record_audit_event
from tests.conftest import auth_headers, register_tenant


def test_health_and_openapi_contract(client: TestClient) -> None:
    health = client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["services"]["postgres"]["ok"] is True
    assert "X-Correlation-ID" in health.headers

    spec = client.get("/openapi.json")
    assert spec.status_code == 200
    paths = spec.json()["paths"]
    assert "/api/v1/auth/register" in paths
    assert "/api/v1/audit-events" in paths
    assert "/api/v1/overview" in paths


def test_auth_failure_and_invalid_credentials(client: TestClient) -> None:
    # Unauthenticated request must be rejected
    resp = client.get("/api/v1/overview")
    assert resp.status_code == 401
    assert resp.json()["error"]["category"] == "authentication_error"

    # Invalid bearer token must be rejected
    resp = client.get("/api/v1/overview", headers={"Authorization": "Bearer invalid.jwt.token"})
    assert resp.status_code == 401

    # Invalid login password must be rejected
    tenant = register_tenant(client, email="valid-user@example.com", password="CorrectPassword1!")
    bad_login = client.post(
        "/api/v1/auth/login",
        json={"email": "valid-user@example.com", "password": "WrongPassword9!"},
    )
    assert bad_login.status_code == 401
    assert bad_login.json()["error"]["code"] == "unauthorized"

    # Valid login succeeds
    good_login = client.post(
        "/api/v1/auth/login",
        json={"email": "valid-user@example.com", "password": "CorrectPassword1!"},
    )
    assert good_login.status_code == 200
    assert good_login.json()["active_organization"]["id"] == tenant["active_organization"]["id"]


def test_tenant_isolation_and_rbac_enforcement(client: TestClient) -> None:
    tenant_a = register_tenant(client, org_name="Org Alpha", org_slug="org-alpha")
    tenant_b = register_tenant(client, org_name="Org Beta", org_slug="org-beta")

    org_a_id = tenant_a["active_organization"]["id"]
    org_b_id = tenant_b["active_organization"]["id"]

    # Cross-tenant access via X-Organization-ID spoofing MUST be denied (403)
    spoof = client.get(
        "/api/v1/audit-events",
        headers=auth_headers(tenant_a["access_token"], org_id=org_b_id),
    )
    assert spoof.status_code == 403
    assert spoof.json()["error"]["category"] == "authorization_error"

    # Org A audit events must never include Org B audit events
    audit_a = client.get(
        "/api/v1/audit-events",
        headers=auth_headers(tenant_a["access_token"], org_id=org_a_id),
    )
    assert audit_a.status_code == 200
    items_a = audit_a.json()["items"]
    assert len(items_a) >= 1
    assert all(ev["organization_id"] == org_a_id for ev in items_a)

    # RBAC: owner adds a viewer member; viewer cannot add memberships (403)
    add_viewer = client.post(
        "/api/v1/memberships",
        headers=auth_headers(tenant_a["access_token"], org_id=org_a_id),
        json={
            "email": "viewer-a@example.com",
            "full_name": "Read Only Viewer",
            "password": "ViewerPassword123!",
            "role": "viewer",
        },
    )
    assert add_viewer.status_code == 201

    viewer_login = client.post(
        "/api/v1/auth/login",
        json={"email": "viewer-a@example.com", "password": "ViewerPassword123!"},
    )
    assert viewer_login.status_code == 200
    viewer_token = viewer_login.json()["access_token"]

    # Viewer can read overview and audit logs
    assert (
        client.get("/api/v1/overview", headers=auth_headers(viewer_token, org_a_id)).status_code
        == 200
    )
    # Viewer cannot create new memberships (admin/owner only)
    forbidden = client.post(
        "/api/v1/memberships",
        headers=auth_headers(viewer_token, org_a_id),
        json={
            "email": "escalated@example.com",
            "full_name": "Should Fail",
            "password": "EscalationPassword1!",
            "role": "admin",
        },
    )
    assert forbidden.status_code == 403


def test_audit_persistence_and_secret_redaction(client: TestClient) -> None:
    tenant = register_tenant(client, org_name="Audit Corp", org_slug="audit-corp")
    org_id = uuid.UUID(tenant["active_organization"]["id"])
    corr_id = f"corr-{uuid.uuid4().hex[:8]}"

    db = get_session_factory()()
    try:
        record_audit_event(
            db,
            organization_id=org_id,
            operation="connector.auth.test",
            result="failure",
            correlation_id=corr_id,
            error_category="authentication_error",
            message="Failed with Authorization: Bearer super-secret-token-value",
            details={
                "api_key": "raw-api-key-123",
                "nested": {"client_secret": "raw-client-secret-999", "safe_field": "visible"},
            },
        )
        db.commit()
    finally:
        db.close()

    resp = client.get(
        f"/api/v1/audit-events?correlation_id={corr_id}",
        headers=auth_headers(tenant["access_token"], str(org_id)),
    )
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) == 1
    ev = items[0]
    assert ev["correlation_id"] == corr_id
    assert ev["operation"] == "connector.auth.test"
    assert ev["result"] == "failure"
    assert ev["error_category"] == "authentication_error"
    assert "super-secret-token-value" not in ev["message"]
    assert REDACTED_VALUE in ev["message"]
    assert ev["details"]["api_key"] == REDACTED_VALUE
    assert ev["details"]["nested"]["client_secret"] == REDACTED_VALUE
    assert ev["details"]["nested"]["safe_field"] == "visible"


def test_crypto_encryption_roundtrip_and_redaction() -> None:
    version, ciphertext = encrypt_secret_dict({"api_key": "k-12345", "refresh_token": "rt-99"})
    assert version == "v1"
    assert "k-12345" not in ciphertext
    assert "rt-99" not in ciphertext
    decrypted = decrypt_secret_dict(ciphertext, key_version=version)
    assert decrypted == {"api_key": "k-12345", "refresh_token": "rt-99"}

    sanitized = redact_data({"Authorization": "Bearer abc.def.ghi", "count": 5})
    assert sanitized["Authorization"] == REDACTED_VALUE
    assert sanitized["count"] == 5
