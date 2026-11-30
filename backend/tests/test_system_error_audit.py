"""System-Wide Error Audit Regression Tests: Placeholder URLs, DNS, TLS, Timeout, Auth & 7-Check Verification."""
from __future__ import annotations

import socket
import uuid
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from tests.conftest import auth_headers, register_tenant


def _create_manifest(client: TestClient, headers: dict[str, str], *, key: str, is_test: bool = False) -> str:
    resp = client.post(
        "/api/v1/connectors",
        headers=headers,
        json={
            "connector_key": key,
            "provider_name": "Test Provider" if is_test else "External Provider",
            "product_name": key,
            "product_version": "1.0",
            "connector_version": "1.0.0",
            "is_test_provider": is_test,
            "auth_methods": ["bearer_token", "api_key"],
            "supported_resources": [
                {
                    "name": "customers",
                    "operations": ["read", "list"],
                    "supports_read": True,
                    "supports_write": False,
                    "supports_delete": False,
                    "supports_compensation": False,
                }
            ],
            "supported_operations": ["read", "list"],
            "pagination_capabilities": {
                "strategies": ["offset"],
                "max_page_size": 100,
                "default_page_size": 50,
            },
            "webhook_capabilities": {
                "supported": False,
                "signature_verification": False,
                "signature_header": None,
                "event_types": [],
            },
            "polling_capabilities": {
                "supported": True,
                "min_interval_seconds": 60,
                "supports_incremental_cursor": False,
            },
            "rate_limit_behavior": {
                "requests_per_minute": 60,
                "burst_limit": 10,
                "respects_retry_after": True,
                "rate_limit_headers": [],
            },
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def test_placeholder_and_invalid_endpoints_rejected(client: TestClient):
    tenant = register_tenant(client, org_name="Placeholder Guard Org", email=f"pg_{uuid.uuid4().hex[:6]}@example.com")
    headers = auth_headers(tenant["access_token"])
    manifest_id = _create_manifest(client, headers, key="generic-rest")

    # 1. Placeholder hostnames must be rejected before DNS
    for bad_url in (
        "https://api.example.com",
        "https://api.example.com/graphql",
        "https://your-company.erpnext.com",
        "https://sub.example.org/v1",
    ):
        resp = client.post(
            "/api/v1/connections",
            headers=headers,
            json={
                "connector_manifest_id": manifest_id,
                "name": f"Bad {uuid.uuid4().hex[:4]}",
                "base_url": bad_url,
                "auth_method": "bearer_token",
            },
        )
        assert resp.status_code == 400, f"Expected 400 for {bad_url}, got {resp.status_code}"
        body = resp.json()
        assert body["error"]["category"] == "ssrf_blocked"
        assert "Placeholder hostname" in body["error"]["message"]
        assert body["error"]["correlation_id"]

    # 2. Missing / invalid URLs rejected
    for invalid_url in ("", "not-a-url", "ftp://files.valid-domain.com"):
        resp = client.post(
            "/api/v1/connections",
            headers=headers,
            json={
                "connector_manifest_id": manifest_id,
                "name": f"Inv {uuid.uuid4().hex[:4]}",
                "base_url": invalid_url,
                "auth_method": "bearer_token",
            },
        )
        assert resp.status_code in (400, 422)


def test_health_check_granular_checks_dns_timeout_tls_auth_and_retry(client: TestClient):
    tenant = register_tenant(client, org_name="Health Checks Org", email=f"hc_{uuid.uuid4().hex[:6]}@example.com")
    headers = auth_headers(tenant["access_token"])
    manifest_id = _create_manifest(client, headers, key="generic-rest")

    with patch("app.modules.integration_engine.service.validate_outbound_url", side_effect=lambda u, **kw: u):
        conn = client.post(
            "/api/v1/connections",
            headers=headers,
            json={
                "connector_manifest_id": manifest_id,
                "name": "External REST",
                "base_url": "https://api.real-vendor-test.com",
                "auth_method": "bearer_token",
            },
        )
    assert conn.status_code == 201, conn.text
    conn_id = conn.json()["id"]

    cred_resp = client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"bearer_token": "super-secret-token-value"},
    )
    assert cred_resp.status_code in (200, 201)
    assert "super-secret-token-value" not in cred_resp.text

    # 1. DNS failure -> dns_resolution failed, network_connection not_tested
    with patch("app.modules.integration_engine.ssrf.socket.getaddrinfo", side_effect=socket.gaierror("Name not resolved")):
        hc_dns = client.post(f"/api/v1/connections/{conn_id}/health-check", headers=headers, json={})
    assert hc_dns.status_code == 200
    b_dns = hc_dns.json()
    assert b_dns["healthy"] is False
    assert b_dns["checks"]["dns_resolution"]["status"] == "failed"
    assert b_dns["checks"]["network_connection"]["status"] == "not_tested"

    # 2. Timeout -> dns passed, network_connection failed
    with (
        patch("app.modules.auth_manager.service.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch("app.modules.auth_manager.service.httpx.Client.get", side_effect=httpx.ReadTimeout("timed out")),
    ):
        hc_to = client.post(f"/api/v1/connections/{conn_id}/health-check", headers=headers, json={})
    b_to = hc_to.json()
    assert b_to["healthy"] is False
    assert b_to["error_category"] == "timeout_error"
    assert b_to["checks"]["dns_resolution"]["status"] == "passed"
    assert b_to["checks"]["network_connection"]["status"] == "failed"

    # 3. TLS failure -> dns passed, network passed, tls_verification failed
    with (
        patch("app.modules.auth_manager.service.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch("app.modules.auth_manager.service.httpx.Client.get", side_effect=httpx.ConnectError("SSL certificate verify failed")),
    ):
        hc_tls = client.post(f"/api/v1/connections/{conn_id}/health-check", headers=headers, json={})
    b_tls = hc_tls.json()
    assert b_tls["healthy"] is False
    assert b_tls["error_category"] == "tls_error"
    assert b_tls["checks"]["tls_verification"]["status"] == "failed"

    # 4. Authentication failure (401) -> dns/network/tls passed, authentication failed
    with (
        patch("app.modules.auth_manager.service.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch(
            "app.modules.auth_manager.service.httpx.Client.get",
            return_value=httpx.Response(401, text="Unauthorized"),
        ),
    ):
        hc_auth = client.post(f"/api/v1/connections/{conn_id}/health-check", headers=headers, json={})
    b_auth = hc_auth.json()
    assert b_auth["healthy"] is False
    assert b_auth["http_status"] == 401
    assert b_auth["checks"]["network_connection"]["status"] == "passed"
    assert b_auth["checks"]["authentication"]["status"] == "failed"

    # 5. Retry succeeds (200) -> all checks passed and connection recovers to active
    with (
        patch("app.modules.auth_manager.service.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch(
            "app.modules.auth_manager.service.httpx.Client.get",
            return_value=httpx.Response(200, json={"ok": True}),
        ),
    ):
        hc_ok = client.post(f"/api/v1/connections/{conn_id}/health-check", headers=headers, json={})
    b_ok = hc_ok.json()
    assert b_ok["healthy"] is True
    assert b_ok["checks"]["dns_resolution"]["status"] == "passed"
    assert b_ok["checks"]["network_connection"]["status"] == "passed"
    assert b_ok["checks"]["tls_verification"]["status"] == "passed"
    assert b_ok["checks"]["authentication"]["status"] == "passed"
    assert b_ok["checks"]["capabilities"]["status"] == "passed"


def test_local_test_provider_verification_without_external_dns(client: TestClient):
    tenant = register_tenant(client, org_name="Local Test Org", email=f"ltp_{uuid.uuid4().hex[:6]}@example.com")
    headers = auth_headers(tenant["access_token"])
    manifest_id = _create_manifest(client, headers, key="generic-local-test-provider", is_test=True)

    conn = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": manifest_id,
            "name": "Local Test Provider",
            "base_url": "http://127.0.0.1:8100",
            "auth_method": "api_key",
        },
    )
    assert conn.status_code == 201, conn.text
    conn_id = conn.json()["id"]

    client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"api_key": "dev-local-key"},
    )

    with patch(
        "app.modules.auth_manager.service.httpx.Client.get",
        return_value=httpx.Response(200, json={"status": "healthy"}),
    ):
        hc = client.post(f"/api/v1/connections/{conn_id}/health-check", headers=headers, json={})
    assert hc.status_code == 200
    body = hc.json()
    assert body["healthy"] is True
    assert body["checks"]["tls_verification"]["status"] == "not_applicable"
    assert body["checks"]["authentication"]["status"] == "passed"


def test_generic_rest_no_auth_configurable_probe_and_404_failure(client: TestClient):
    tenant = register_tenant(client, org_name="Public REST Org", email=f"pub_{uuid.uuid4().hex[:6]}@example.com")
    headers = auth_headers(tenant["access_token"])
    manifest_id = _create_manifest(client, headers, key="generic-rest")

    # 1. Create connection with auth_method="none" and custom health_check_method/path
    with patch("app.modules.integration_engine.service.validate_outbound_url", side_effect=lambda u, **kw: u):
        conn = client.post(
            "/api/v1/connections",
            headers=headers,
            json={
                "connector_manifest_id": manifest_id,
                "name": "JSONPlaceholder Public API",
                "base_url": "https://jsonplaceholder.typicode.com",
                "auth_method": "none",
                "extra_config": {
                    "health_check_method": "GET",
                    "health_check_path": "/posts/1",
                },
            },
        )
    assert conn.status_code == 201, conn.text
    conn_id = conn.json()["id"]

    # 2. HTTP 200 on GET /posts/1 -> healthy=True, authentication=not_applicable
    with (
        patch("app.modules.auth_manager.service.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch(
            "app.modules.auth_manager.service.httpx.Client.get",
            return_value=httpx.Response(200, json={"id": 1, "title": "sunt aut facere"}),
        ) as mock_get,
    ):
        hc_ok = client.post(f"/api/v1/connections/{conn_id}/health-check", headers=headers, json={})
    assert hc_ok.status_code == 200
    assert mock_get.call_args.args[0] == "https://jsonplaceholder.typicode.com/posts/1"
    b_ok = hc_ok.json()
    assert b_ok["healthy"] is True
    assert b_ok["checks"]["authentication"]["status"] == "not_applicable"
    assert b_ok["checks"]["capabilities"]["status"] == "passed"

    # 3. HTTP 404 on /nonexistent -> healthy=False, capabilities=failed (never treated as valid)
    with (
        patch("app.modules.auth_manager.service.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch(
            "app.modules.auth_manager.service.httpx.Client.get",
            return_value=httpx.Response(404, text="Not Found"),
        ),
    ):
        hc_404 = client.post(
            f"/api/v1/connections/{conn_id}/health-check",
            headers=headers,
            json={"probe_path": "/nonexistent", "probe_method": "GET"},
        )
    assert hc_404.status_code == 200
    b_404 = hc_404.json()
    assert b_404["healthy"] is False
    assert b_404["http_status"] == 404
    assert b_404["checks"]["capabilities"]["status"] == "failed"



def test_http_logging_redacts_telegram_bot_token():
    import logging

    import httpx

    from app.core.telemetry import RedactingLogFilter

    sample_token = "12345:fixture_only_value"
    record = logging.LogRecord(
        "httpx", logging.INFO, __file__, 1, "Request to %s",
        (httpx.URL(f"https://api.telegram.org/bot{sample_token}/sendMessage"),), None,
    )
    assert RedactingLogFilter().filter(record)
    message = record.getMessage()
    assert sample_token not in message
    assert "/bot[REDACTED]/sendMessage" in message
