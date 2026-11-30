from __future__ import annotations

import time
import uuid

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory
from app.modules.auth_manager.models import ConnectionCredential
from tests.conftest import auth_headers, register_tenant
from tests.test_module1_connector_registry import _sample_test_provider_manifest


def _create_conn_and_active_def(
    client: TestClient,
    test_provider_url: str,
    *,
    auth_method: str,
    conn_name: str = "Auth Test Conn",
) -> tuple[dict[str, str], str]:
    tenant = register_tenant(client, org_name=f"Org {uuid.uuid4().hex[:6]}")
    headers = auth_headers(tenant["access_token"], tenant["active_organization"]["id"])
    m = client.post(
        "/api/v1/connectors",
        headers=headers,
        json=_sample_test_provider_manifest("1.0.0"),
    )
    assert m.status_code == 201
    c = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": m.json()["id"],
            "name": conn_name,
            "auth_method": auth_method,
            "base_url": test_provider_url,
        },
    )
    assert c.status_code == 201, c.text
    conn_id = c.json()["id"]

    d = client.post(
        f"/api/v1/connections/{conn_id}/definitions",
        headers=headers,
        json={
            "base_url": test_provider_url,
            "resources": [
                {"name": "list_customers", "method": "GET", "path": "/api/customers"},
            ],
        },
    )
    assert d.status_code == 201
    act = client.post(
        f"/api/v1/connections/{conn_id}/definitions/{d.json()['id']}/activate",
        headers=headers,
    )
    assert act.status_code == 200
    return headers, conn_id


def test_encrypted_api_key_invalid_credentials_and_rotation(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key"
    )

    # 1. Store INVALID api key -> health check fails with authentication_error
    bad_store = client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"api_key": "wrong-key-999", "api_key_header": "X-API-Key"},
    )
    assert bad_store.status_code == 201
    assert "wrong-key-999" not in bad_store.text

    # Verify DB stores ciphertext, never plaintext
    db = get_session_factory()()
    try:
        cred_row = db.execute(
            select(ConnectionCredential).where(ConnectionCredential.connection_id == uuid.UUID(conn_id))
        ).scalar_one()
        assert "wrong-key-999" not in cred_row.encrypted_payload
    finally:
        db.close()

    hc_bad = client.post(
        f"/api/v1/connections/{conn_id}/health-check",
        headers=headers,
        json={"resource_name": "list_customers"},
    )
    assert hc_bad.status_code == 200
    assert hc_bad.json()["healthy"] is False
    assert hc_bad.json()["error_category"] == "authentication_error"

    # 2. Rotate to VALID api key -> v2 active, v1 rotated, health check passes!
    good_store = client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"api_key": "test-api-key-valid", "api_key_header": "X-API-Key"},
    )
    assert good_store.status_code == 201
    assert good_store.json()["version"] == 2

    hc_good = client.post(
        f"/api/v1/connections/{conn_id}/health-check",
        headers=headers,
        json={"resource_name": "list_customers"},
    )
    assert hc_good.status_code == 200
    assert hc_good.json()["healthy"] is True

    # Execute through integration engine uses encrypted credential automatically
    exec_ok = client.post(
        f"/api/v1/connections/{conn_id}/execute",
        headers=headers,
        json={"resource_name": "list_customers"},
    )
    assert exec_ok.status_code == 200
    assert len(exec_ok.json()["items"]) == 2


def test_oauth2_pkce_csrf_token_expiration_refresh_rotation_and_revocation(
    client: TestClient, test_provider_url: str
) -> None:
    # Configure very short token TTL (1s) and refresh-token rotation on test provider
    httpx.post(
        f"{test_provider_url}/__test__/config",
        json={"token_ttl_seconds": 1, "rotate_refresh_tokens": True},
        timeout=5.0,
    )

    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="oauth2_auth_code_pkce"
    )

    # 1. Start OAuth 2.0 PKCE flow
    start = client.post(
        f"/api/v1/connections/{conn_id}/oauth/authorize",
        headers=headers,
        json={
            "authorize_url": f"{test_provider_url}/oauth/authorize",
            "token_url": f"{test_provider_url}/oauth/token",
            "revoke_url": f"{test_provider_url}/oauth/revoke",
            "client_id": "test-client-id",
            "client_secret": "test-client-secret",
            "redirect_uri": "https://rch.example.com/callback",
            "scopes": ["read:all", "write:all"],
        },
    )
    assert start.status_code == 200, start.text
    start_body = start.json()
    assert start_body["code_challenge_method"] == "S256"

    # Simulate user approving authorization at the test provider
    provider_auth = httpx.get(start_body["authorization_url"], timeout=5.0)
    assert provider_auth.status_code == 200
    auth_code = provider_auth.json()["code"]
    returned_state = provider_auth.json()["state"]

    # 2. Tampered CSRF state MUST be rejected
    csrf_fail = client.post(
        f"/api/v1/connections/{conn_id}/oauth/callback",
        headers=headers,
        json={"code": auth_code, "state": "forged-csrf-state-value"},
    )
    assert csrf_fail.status_code == 400
    assert csrf_fail.json()["error"]["code"] == "invalid_oauth_state"

    # 3. Valid callback completes PKCE verification and stores v1 encrypted token
    cb_ok = client.post(
        f"/api/v1/connections/{conn_id}/oauth/callback",
        headers=headers,
        json={"code": auth_code, "state": returned_state},
    )
    assert cb_ok.status_code == 200, cb_ok.text
    assert cb_ok.json()["version"] == 1
    assert cb_ok.json()["metadata_safe"]["has_refresh_token"] is True

    # Reusing the same state MUST be rejected
    replay_fail = client.post(
        f"/api/v1/connections/{conn_id}/oauth/callback",
        headers=headers,
        json={"code": auth_code, "state": returned_state},
    )
    assert replay_fail.status_code == 400

    # 4. Wait for 1s TTL token to expire, then execute -> auto-refreshes & rotates refresh token -> v2!
    time.sleep(1.2)
    exec_after_expiry = client.post(
        f"/api/v1/connections/{conn_id}/execute",
        headers=headers,
        json={"resource_name": "list_customers"},
    )
    assert exec_after_expiry.status_code == 200, exec_after_expiry.text

    creds = client.get(f"/api/v1/connections/{conn_id}/credentials", headers=headers).json()
    assert creds[0]["version"] == 2
    assert creds[0]["status"] == "active"
    assert creds[0]["metadata_safe"]["rotated_refresh_token"] is True
    assert creds[1]["status"] == "rotated"

    # 5. Revoke credentials -> status=revoked, subsequent health-check fails
    rev = client.post(f"/api/v1/connections/{conn_id}/credentials/revoke", headers=headers)
    assert rev.status_code == 200
    assert rev.json()["status"] == "revoked"
    hc_after_rev = client.post(
        f"/api/v1/connections/{conn_id}/health-check",
        headers=headers,
        json={"resource_name": "list_customers"},
    )
    assert hc_after_rev.json()["healthy"] is False


def test_oauth2_client_credentials_and_tenant_isolation(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="oauth2_client_credentials"
    )
    stored = client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={
            "client_id": "test-client-id",
            "client_secret": "test-client-secret",
            "token_url": f"{test_provider_url}/oauth/token",
            "scopes": ["read:orders"],
        },
    )
    assert stored.status_code == 201, stored.text
    assert stored.json()["token_expires_at"] is not None

    # Execute succeeds with client_credentials token
    ex = client.post(
        f"/api/v1/connections/{conn_id}/execute",
        headers=headers,
        json={"resource_name": "list_customers"},
    )
    assert ex.status_code == 200

    # Other tenant CANNOT inspect or refresh credentials
    other = register_tenant(client, org_name="Other Tenant")
    other_headers = auth_headers(other["access_token"], other["active_organization"]["id"])
    assert client.get(f"/api/v1/connections/{conn_id}/credentials", headers=other_headers).status_code == 404
    assert client.post(f"/api/v1/connections/{conn_id}/credentials/refresh", headers=other_headers).status_code == 404
