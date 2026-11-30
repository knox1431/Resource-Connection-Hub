from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from app.modules.integration_engine.ssrf import SSRFBlockedError, validate_outbound_url
from tests.conftest import auth_headers, register_tenant
from tests.test_module1_connector_registry import _sample_test_provider_manifest


def _setup_test_provider_connection(
    client: TestClient,
    test_provider_url: str,
    *,
    pagination_strategy: str = "cursor",
    timeout_read: float = 5.0,
) -> tuple[dict[str, str], str, str]:
    tenant = register_tenant(client, org_name="Engine Org")
    headers = auth_headers(tenant["access_token"], tenant["active_organization"]["id"])

    manifest_resp = client.post(
        "/api/v1/connectors",
        headers=headers,
        json=_sample_test_provider_manifest("1.0.0"),
    )
    assert manifest_resp.status_code == 201, manifest_resp.text
    manifest_id = manifest_resp.json()["id"]

    conn_resp = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": manifest_id,
            "name": "Local Test Provider Conn",
            "auth_method": "api_key",
            "base_url": test_provider_url,
            "timeout_seconds": 10,
        },
    )
    assert conn_resp.status_code == 201, conn_resp.text
    conn_id = conn_resp.json()["id"]

    def_resp = client.post(
        f"/api/v1/connections/{conn_id}/definitions",
        headers=headers,
        json={
            "base_url": test_provider_url,
            "default_headers": {"X-API-Key": "test-api-key-valid"},
            "resources": [
                {
                    "name": "list_customers",
                    "method": "GET",
                    "path": "/api/customers",
                    "query_params": ["limit", "cursor", "offset"],
                    "response_schema": {
                        "type": "object",
                        "required": ["items", "total"],
                        "properties": {
                            "items": {"type": "array"},
                            "total": {"type": "integer"},
                        },
                    },
                },
                {
                    "name": "create_customer",
                    "method": "POST",
                    "path": "/api/customers",
                    "request_schema": {
                        "type": "object",
                        "required": ["company_name"],
                        "properties": {"company_name": {"type": "string"}},
                    },
                },
            ],
            "pagination_rules": {
                "strategy": pagination_strategy,
                "page_size_param": "limit",
                "default_page_size": 2,
                "cursor_param": "cursor",
                "cursor_response_path": "next_cursor",
                "offset_param": "offset",
                "items_path": "items",
                "max_pages": 10,
            },
            "timeout_settings": {
                "connect_seconds": 2.0,
                "read_seconds": timeout_read,
                "write_seconds": timeout_read,
            },
            "rate_limit_settings": {
                "requests_per_minute": 300,
                "respect_retry_after": True,
            },
        },
    )
    assert def_resp.status_code == 201, def_resp.text
    def_id = def_resp.json()["id"]

    act = client.post(
        f"/api/v1/connections/{conn_id}/definitions/{def_id}/activate",
        headers=headers,
    )
    assert act.status_code == 200, act.text
    return headers, conn_id, def_id


def test_ssrf_protection_blocks_private_metadata_and_bad_schemes(client: TestClient) -> None:
    for bad_url in [
        "http://127.0.0.1:8000/secret",
        "https://127.0.0.1/secret",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.5/internal",
        "https://192.168.1.1/router",
        "file:///etc/passwd",
        "ftp://example.com/file",
        "https://user:pass@example.com/api",
        "https://metadata.google.internal/computeMetadata/v1/",
    ]:
        with pytest.raises(SSRFBlockedError):
            validate_outbound_url(bad_url, allow_test_provider_host=False, resolve_dns=False)

    # Non-test-provider connection MUST reject localhost/private base_url at API layer
    tenant = register_tenant(client, org_name="SSRF Org")
    headers = auth_headers(tenant["access_token"], tenant["active_organization"]["id"])
    prod_manifest = _sample_test_provider_manifest("1.0.0")
    prod_manifest["connector_key"] = "vendor-generic-erp"
    prod_manifest["is_test_provider"] = False
    m_resp = client.post("/api/v1/connectors", headers=headers, json=prod_manifest)
    assert m_resp.status_code == 201

    bad_conn = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": m_resp.json()["id"],
            "name": "Blocked SSRF Conn",
            "auth_method": "api_key",
            "base_url": "http://169.254.169.254",
        },
    )
    assert bad_conn.status_code == 400
    assert bad_conn.json()["error"]["category"] == "ssrf_blocked"


def test_pagination_cursor_and_offset_against_test_provider(
    client: TestClient, test_provider_url: str
) -> None:
    # Seed 5 customers so page_size=2 requires 3 pages
    seed_items = [
        {"ext_id": f"C-{i}", "company_name": f"Customer {i}", "status": "active"}
        for i in range(1, 6)
    ]
    httpx.post(f"{test_provider_url}/__test__/seed/customers", json={"items": seed_items}, timeout=5.0)

    # 1. Cursor pagination
    headers, conn_id, _ = _setup_test_provider_connection(
        client, test_provider_url, pagination_strategy="cursor"
    )
    exec_resp = client.post(
        f"/api/v1/connections/{conn_id}/execute",
        headers=headers,
        json={"resource_name": "list_customers", "paginate": True},
    )
    assert exec_resp.status_code == 200, exec_resp.text
    body = exec_resp.json()
    assert body["pages_fetched"] == 3
    assert len(body["items"]) == 5
    assert [i["ext_id"] for i in body["items"]] == ["C-1", "C-2", "C-3", "C-4", "C-5"]

    # 2. Offset pagination
    headers2, conn_id2, _ = _setup_test_provider_connection(
        client, test_provider_url, pagination_strategy="offset"
    )
    exec_resp2 = client.post(
        f"/api/v1/connections/{conn_id2}/execute",
        headers=headers2,
        json={"resource_name": "list_customers", "paginate": True},
    )
    assert exec_resp2.status_code == 200, exec_resp2.text
    assert exec_resp2.json()["pages_fetched"] == 3
    assert len(exec_resp2.json()["items"]) == 5


def test_api_timeout_rate_limiting_and_malformed_response(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, _ = _setup_test_provider_connection(
        client, test_provider_url, timeout_read=0.5
    )

    # 1. API Timeout
    httpx.post(f"{test_provider_url}/__test__/faults", json={"delay_ms": 1200}, timeout=5.0)
    timeout_resp = client.post(
        f"/api/v1/connections/{conn_id}/execute",
        headers=headers,
        json={"resource_name": "list_customers"},
    )
    assert timeout_resp.status_code == 504
    assert timeout_resp.json()["error"]["category"] == "timeout"

    # Reset delay, trigger 429 rate limit with Retry-After
    httpx.post(
        f"{test_provider_url}/__test__/faults",
        json={"delay_ms": 0, "rate_limit_remaining": 1, "retry_after_seconds": 7},
        timeout=5.0,
    )
    rl_resp = client.post(
        f"/api/v1/connections/{conn_id}/execute",
        headers=headers,
        json={"resource_name": "list_customers"},
    )
    assert rl_resp.status_code == 429
    assert rl_resp.json()["error"]["category"] == "rate_limited"
    assert rl_resp.json()["error"]["details"]["retry_after"] == "7"

    # 3. Malformed JSON response
    httpx.post(
        f"{test_provider_url}/__test__/faults",
        json={"malformed_remaining": 1},
        timeout=5.0,
    )
    mal_resp = client.post(
        f"/api/v1/connections/{conn_id}/execute",
        headers=headers,
        json={"resource_name": "list_customers"},
    )
    assert mal_resp.status_code == 502
    assert mal_resp.json()["error"]["category"] == "malformed_response"

    # 4. Request schema validation blocks invalid outbound payload before network call
    bad_req = client.post(
        f"/api/v1/connections/{conn_id}/execute",
        headers=headers,
        json={"resource_name": "create_customer", "json_body": {"wrong_field": 123}},
    )
    assert bad_req.status_code == 400
    assert bad_req.json()["error"]["code"] == "request_schema_mismatch"


def test_openapi_import_and_external_ref_blocking(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, _ = _setup_test_provider_connection(client, test_provider_url)

    valid_spec = f"""
openapi: 3.0.3
info:
  title: Local Test Provider Subset
  version: 1.0.0
servers:
  - url: {test_provider_url}
paths:
  /api/products:
    get:
      operationId: list_products
      parameters:
        - name: limit
          in: query
          schema:
            type: integer
      responses:
        '200':
          description: ok
          content:
            application/json:
              schema:
                type: object
                required: [items]
                properties:
                  items:
                    type: array
"""
    imp = client.post(
        f"/api/v1/connections/{conn_id}/definitions/import-openapi",
        headers=headers,
        json={"spec_content": valid_spec},
    )
    assert imp.status_code == 201, imp.text
    imp_body = imp.json()
    assert imp_body["is_validated"] is True
    assert imp_body["openapi_source_checksum"] is not None
    assert any(r["name"] == "list_products" for r in imp_body["resources"])

    # External $ref MUST be blocked (SSRF protection on OpenAPI import)
    malicious_spec = """
openapi: 3.0.3
info:
  title: Evil Spec
  version: 1.0.0
paths:
  /api/evil:
    get:
      responses:
        '200':
          description: ok
          content:
            application/json:
              schema:
                $ref: 'http://169.254.169.254/latest/meta-data/'
"""
    blocked = client.post(
        f"/api/v1/connections/{conn_id}/definitions/import-openapi",
        headers=headers,
        json={"spec_content": malicious_spec},
    )
    assert blocked.status_code == 400
    assert blocked.json()["error"]["category"] == "ssrf_blocked"
