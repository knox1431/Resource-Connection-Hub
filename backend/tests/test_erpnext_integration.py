"""Stage 3B ERPNext VMS Real Provider Integration Tests.

Separates deterministic mocked contract/HTTP tests from controlled live
read-only verification against the configured ERPNext instance.
"""
from __future__ import annotations

import json
import os
import pathlib
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.errors import RCHError
from app.modules.integration_engine.adapters import get_provider_adapter
from app.modules.integration_engine.http_client import execute_outbound_operation
from tests.conftest import auth_headers, register_tenant


def _load_erpnext_env_from_env_or_local() -> tuple[str | None, str | None, str | None]:
    api_key = os.environ.get("ERPNEXT_API_KEY")
    api_secret = os.environ.get("ERPNEXT_SECRET_KEY")
    base_url = os.environ.get("ERPNEXT_URL")
    env_file = pathlib.Path(__file__).resolve().parents[2] / ".env.local"
    if env_file.exists():
        for raw in env_file.read_text(encoding="utf-8").splitlines():
            s = raw.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            key_name = k.strip()
            val = v.strip().strip('"').strip("'")
            if key_name == "ERPNEXT_API_KEY" and not api_key and val:
                api_key = val
            elif key_name == "ERPNEXT_SECRET_KEY" and not api_secret and val:
                api_secret = val
            elif key_name == "ERPNEXT_URL" and not base_url and val:
                base_url = val
    return api_key, api_secret, base_url


def _setup_erpnext_connection(
    client: TestClient,
    *,
    org_name: str,
    base_url: str,
    api_key: str,
    api_secret: str,
) -> tuple[dict[str, str], str]:
    tenant = register_tenant(client, org_name=org_name)
    headers = auth_headers(tenant["access_token"], tenant["active_organization"]["id"])

    adapter = get_provider_adapter("erpnext-vms")
    assert adapter is not None
    manifest_resp = client.post(
        "/api/v1/connectors",
        headers=headers,
        json=adapter.build_manifest_template(),
    )
    assert manifest_resp.status_code == 201, manifest_resp.text
    manifest_id = manifest_resp.json()["id"]

    with (
        patch("app.modules.integration_engine.service.validate_outbound_url", side_effect=lambda url, **kw: url),
        patch("app.modules.auth_manager.service.validate_outbound_url", side_effect=lambda url, **kw: url),
    ):
        conn_resp = client.post(
            "/api/v1/connections",
            headers=headers,
            json={
                "connector_manifest_id": manifest_id,
                "name": f"{org_name} ERPNext",
                "auth_method": "api_key",
                "base_url": base_url,
            },
        )
        assert conn_resp.status_code == 201, conn_resp.text
    conn_id = conn_resp.json()["id"]

    cred_resp = client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"api_key": api_key, "api_secret": api_secret},
    )
    assert cred_resp.status_code == 201, cred_resp.text
    assert api_key not in cred_resp.text
    assert api_secret not in cred_resp.text

    def_resp = client.post(
        f"/api/v1/connections/{conn_id}/definitions/from-adapter",
        headers=headers,
        json={"activate": True},
    )
    assert def_resp.status_code == 201, def_resp.text
    return headers, conn_id


# ============================================================================
# 1. Mocked Contract, Auth, Pagination, Discovery & Security Tests
# ============================================================================


def test_erpnext_auth_header_formatting_and_validation() -> None:
    adapter = get_provider_adapter("erpnext-vms")
    assert adapter is not None

    auth_headers_out, auth_query = adapter.build_auth_headers_and_query(
        auth_method="api_key",
        secrets_dict={"api_key": "erp-key-mock", "api_secret": "erp-secret-mock"},
        metadata_safe={},
        extra_config={},
    )
    assert auth_headers_out == {"Authorization": "token erp-key-mock:erp-secret-mock"}
    assert auth_query == {}

    bad_val = adapter.validate_credentials(
        auth_method="api_key",
        credential_payload={"api_key": "erp-key-only"},
    )
    assert bad_val.valid is False
    assert "erp-key-only" not in json.dumps(bad_val.redacted_summary)

    good_val = adapter.validate_credentials(
        auth_method="api_key",
        credential_payload={"api_key": "erp-key-mock", "api_secret": "erp-secret-mock"},
    )
    assert good_val.valid is True
    assert "erp-secret-mock" not in json.dumps(good_val.redacted_summary)


def test_erpnext_mocked_invalid_credentials_and_permission_errors(client: TestClient) -> None:
    headers, conn_id = _setup_erpnext_connection(
        client,
        org_name="ERPNext Mocked Auth Org",
        base_url="https://erp.mock.example.com",
        api_key="bad-erp-key",
        api_secret="bad-erp-secret",
    )

    orig_send = httpx.Client.send

    def _mock_401(self, request: httpx.Request, **kwargs):
        if request.url.host == "testserver":
            return orig_send(self, request, **kwargs)
        return httpx.Response(
            401,
            json={"exc_type": "AuthenticationError", "message": "Invalid API Key"},
        )

    with (
        patch("app.modules.auth_manager.service.validate_outbound_url", side_effect=lambda url, **kw: url),
        patch("httpx.Client.send", autospec=True, side_effect=_mock_401),
    ):
        hc_401 = client.post(
            f"/api/v1/connections/{conn_id}/health-check",
            headers=headers,
            json={},
        )
        assert hc_401.status_code == 200
        body = hc_401.json()
        assert body["healthy"] is False
        assert body["error_category"] == "authentication_error"
        assert body["http_status"] == 401

    def _mock_403(self, request: httpx.Request, **kwargs):
        if request.url.host == "testserver":
            return orig_send(self, request, **kwargs)
        return httpx.Response(
            403,
            json={"exc_type": "PermissionError", "message": "Insufficient Permission for Supplier"},
        )

    with (
        patch("app.modules.auth_manager.service.validate_outbound_url", side_effect=lambda url, **kw: url),
        patch("httpx.Client.send", autospec=True, side_effect=_mock_403),
    ):
        hc_403 = client.post(
            f"/api/v1/connections/{conn_id}/health-check",
            headers=headers,
            json={},
        )
        assert hc_403.status_code == 200
        body = hc_403.json()
        assert body["healthy"] is False
        assert body["error_category"] == "authorization_error"
        assert body["http_status"] == 403


def test_erpnext_mocked_doctypes_single_record_fields_and_offset_pagination() -> None:
    adapter = get_provider_adapter("erpnext-vms")
    assert adapter is not None
    definition = adapter.build_default_definition_payload("https://erp.mock.example.com")
    by_name = {r["name"]: r for r in definition["resources"]}

    captured_calls: list[dict] = []

    def _mock_send(request: httpx.Request, **kwargs):
        url = str(request.url)
        params = dict(request.url.params)
        captured_calls.append({"url": url, "params": params, "auth": request.headers.get("Authorization")})
        if "/api/resource/Supplier/" in url:
            return httpx.Response(200, json={"data": {"name": "SUP-001", "supplier_name": "Acme Supplies"}})
        if "/api/resource/Item/" in url:
            return httpx.Response(200, json={"data": {"name": "ITEM-001", "item_name": "Widget A"}})
        if "/api/resource/Purchase%20Order/" in url:
            return httpx.Response(200, json={"data": {"name": "PUR-ORD-2026-00001", "status": "To Receive and Bill"}})
        if "/api/resource/Purchase%20Receipt/" in url:
            return httpx.Response(200, json={"data": {"name": "MAT-PRE-2026-00001", "status": "Completed"}})
        if "/api/resource/Supplier" in url and int(params.get("limit_start", 0)) == 0:
            return httpx.Response(
                200,
                json={"data": [{"name": "SUP-001"}, {"name": "SUP-002"}]},
            )
        if "/api/resource/Supplier" in url and int(params.get("limit_start", 0)) == 2:
            return httpx.Response(
                200,
                json={"data": [{"name": "SUP-003"}]},
            )
        if "/api/resource/Item" in url:
            return httpx.Response(200, json={"data": [{"name": "ITEM-001"}]})
        if "/api/resource/Purchase%20Order" in url:
            return httpx.Response(200, json={"data": [{"name": "PUR-ORD-2026-00001"}]})
        if "/api/resource/Purchase%20Receipt" in url:
            return httpx.Response(200, json={"data": []})
        return httpx.Response(404, json={"exc_type": "DoesNotExistError", "message": "Not found"})

    auth_h, auth_q = adapter.build_auth_headers_and_query(
        auth_method="api_key",
        secrets_dict={"api_key": "k1", "api_secret": "s1"},
        metadata_safe={},
    )

    with (
        patch("app.modules.integration_engine.http_client.validate_outbound_url", side_effect=lambda url, **kw: url),
        patch("httpx.Client.send", side_effect=_mock_send),
    ):
        # Paginated Supplier retrieval across 2 pages
        sup_res = execute_outbound_operation(
            connection_id="erp-mock",
            base_url="https://erp.mock.example.com",
            resource=by_name["list_vendors"],
            default_headers=definition["default_headers"],
            default_query_params={},
            auth_headers=auth_h,
            auth_query_params=auth_q,
            path_params={},
            query_params={"limit_page_length": 2},
            extra_headers={},
            json_body=None,
            pagination_rules=definition["pagination_rules"],
            timeout_settings=definition["timeout_settings"],
            rate_limit_settings=definition["rate_limit_settings"],
            error_mappings=definition["error_mappings"],
            max_response_bytes=definition["max_response_bytes"],
            allow_test_provider_host=False,
            paginate=True,
            adapter=adapter,
        )
        assert sup_res["status_code"] == 200
        assert sup_res["pages_fetched"] == 2
        assert [i["name"] for i in sup_res["items"]] == ["SUP-001", "SUP-002", "SUP-003"]
        assert "fields" in captured_calls[0]["params"]
        assert captured_calls[0]["auth"] == "token k1:s1"

        # Single Supplier get by ID
        get_sup = execute_outbound_operation(
            connection_id="erp-mock",
            base_url="https://erp.mock.example.com",
            resource=by_name["get_vendor"],
            default_headers=definition["default_headers"],
            default_query_params={},
            auth_headers=auth_h,
            auth_query_params=auth_q,
            path_params={"record_id": "SUP-001"},
            query_params={},
            extra_headers={},
            json_body=None,
            pagination_rules=definition["pagination_rules"],
            timeout_settings=definition["timeout_settings"],
            rate_limit_settings=definition["rate_limit_settings"],
            error_mappings=definition["error_mappings"],
            max_response_bytes=definition["max_response_bytes"],
            allow_test_provider_host=False,
            paginate=False,
            adapter=adapter,
        )
        assert get_sup["status_code"] == 200
        assert get_sup["data"]["data"]["supplier_name"] == "Acme Supplies"

        # Item, Purchase Order, Purchase Receipt (including empty-page handling on Purchase Receipt)
        for op_name, expected_items in [
            ("list_products", ["ITEM-001"]),
            ("list_purchase_orders", ["PUR-ORD-2026-00001"]),
            ("list_goods_receipts", []),
        ]:
            r = execute_outbound_operation(
                connection_id="erp-mock",
                base_url="https://erp.mock.example.com",
                resource=by_name[op_name],
                default_headers=definition["default_headers"],
                default_query_params={},
                auth_headers=auth_h,
                auth_query_params=auth_q,
                path_params={},
                query_params={"limit_page_length": 1},
                extra_headers={},
                json_body=None,
                pagination_rules=definition["pagination_rules"],
                timeout_settings=definition["timeout_settings"],
                rate_limit_settings=definition["rate_limit_settings"],
                error_mappings=definition["error_mappings"],
                max_response_bytes=definition["max_response_bytes"],
                allow_test_provider_host=False,
                paginate=False,
                adapter=adapter,
            )
            assert r["status_code"] == 200
            assert [i["name"] for i in r["items"]] == expected_items

        # Single-record detail retrieval for Item, Purchase Order, and Purchase Receipt
        for get_op, rec_id, field, expected_val in [
            ("get_product", "ITEM-001", "item_name", "Widget A"),
            ("get_purchase_order", "PUR-ORD-2026-00001", "status", "To Receive and Bill"),
            ("get_goods_receipt", "MAT-PRE-2026-00001", "status", "Completed"),
        ]:
            gr = execute_outbound_operation(
                connection_id="erp-mock",
                base_url="https://erp.mock.example.com",
                resource=by_name[get_op],
                default_headers=definition["default_headers"],
                default_query_params={},
                auth_headers=auth_h,
                auth_query_params=auth_q,
                path_params={"record_id": rec_id},
                query_params={},
                extra_headers={},
                json_body=None,
                pagination_rules=definition["pagination_rules"],
                timeout_settings=definition["timeout_settings"],
                rate_limit_settings=definition["rate_limit_settings"],
                error_mappings=definition["error_mappings"],
                max_response_bytes=definition["max_response_bytes"],
                allow_test_provider_host=False,
                paginate=False,
                adapter=adapter,
            )
            assert gr["status_code"] == 200
            assert gr["data"]["data"][field] == expected_val


def test_erpnext_mocked_discovery_read_only_and_missing_permissions(client: TestClient) -> None:
    headers, conn_id = _setup_erpnext_connection(
        client,
        org_name="ERPNext Discovery Mock Org",
        base_url="https://erp.mock.example.com",
        api_key="mock-key",
        api_secret="mock-secret",
    )

    def _mock_disc_get(url, **kwargs):
        if "Purchase%20Receipt" in url:
            return httpx.Response(403, json={"exc_type": "PermissionError", "message": "Forbidden"})
        return httpx.Response(200, json={"data": []})

    with (
        patch("app.modules.capability_discovery.service.validate_outbound_url", side_effect=lambda url, **kw: url),
        patch("httpx.Client.get", side_effect=_mock_disc_get),
    ):
        disc = client.post(
            f"/api/v1/connections/{conn_id}/discover",
            headers=headers,
            json={"metadata_path": "/api/resource/Supplier"},
        )
        assert disc.status_code == 200, disc.text
        caps = {c["resource_name"]: c for c in disc.json()["capabilities"]}
        assert set(caps.keys()) == {"vendors", "products", "purchase_orders", "goods_receipts"}
        assert caps["vendors"]["supports_read"] is True
        assert caps["vendors"]["supports_write"] is False
        assert caps["goods_receipts"]["discovery_source"] == "missing_scopes"
        assert caps["goods_receipts"]["supported_operations"] == []


def test_erpnext_credential_encryption_redaction_and_tenant_isolation(client: TestClient) -> None:
    headers_a, conn_a = _setup_erpnext_connection(
        client,
        org_name="ERPNext Tenant A",
        base_url="https://erp-a.mock.example.com",
        api_key="tenant-a-erp-key-secret",
        api_secret="tenant-a-erp-secret-val",
    )
    tenant_b = register_tenant(client, org_name="ERPNext Tenant B")
    headers_b = auth_headers(tenant_b["access_token"], tenant_b["active_organization"]["id"])

    # Tenant A listing credentials never sees secrets
    creds_a = client.get(f"/api/v1/connections/{conn_a}/credentials", headers=headers_a)
    assert creds_a.status_code == 200
    assert "tenant-a-erp-key-secret" not in creds_a.text
    assert "tenant-a-erp-secret-val" not in creds_a.text

    # Tenant B cannot access Tenant A's ERPNext connection
    cross = client.get(f"/api/v1/connections/{conn_a}", headers=headers_b)
    assert cross.status_code == 404

    # SSRF protection blocks metadata / private IP endpoints for ERPNext
    ssrf_resp = client.post(
        "/api/v1/connections",
        headers=headers_a,
        json={
            "connector_manifest_id": client.get("/api/v1/connectors", headers=headers_a).json()[0]["id"],
            "name": "Blocked SSRF ERPNext",
            "auth_method": "api_key",
            "base_url": "https://169.254.169.254",
        },
    )
    assert ssrf_resp.status_code == 400
    assert ssrf_resp.json()["error"]["category"] == "ssrf_blocked"

    # Credential revocation & disconnection
    rev = client.post(f"/api/v1/connections/{conn_a}/credentials/revoke", headers=headers_a)
    assert rev.status_code == 200
    assert rev.json()["status"] == "revoked"


# ============================================================================
# 2. Controlled Live Read-Only ERPNext Verification
# ============================================================================


def test_live_erpnext_connectivity_doctypes_and_discovery(client: TestClient) -> None:
    api_key, api_secret, base_url = _load_erpnext_env_from_env_or_local()
    if not api_key or not api_secret or not base_url:
        pytest.skip("ERPNEXT_API_KEY / ERPNEXT_SECRET_KEY / ERPNEXT_URL not configured locally")

    # 1. Start with invalid secret to prove 401 detection, then rotate to real secret
    headers, conn_id = _setup_erpnext_connection(
        client,
        org_name="ERPNext Live Verify Org",
        base_url=base_url.rstrip("/"),
        api_key=api_key,
        api_secret="invalid-erpnext-secret-test",
    )
    bad_hc = client.post(f"/api/v1/connections/{conn_id}/health-check", headers=headers, json={})
    assert bad_hc.status_code == 200
    assert bad_hc.json()["healthy"] is False
    assert bad_hc.json()["error_category"] == "authentication_error"

    # 2. Rotate to live valid credentials
    rot = client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"api_key": api_key, "api_secret": api_secret},
    )
    assert rot.status_code == 201
    assert rot.json()["version"] == 2
    assert api_key not in rot.text
    assert api_secret not in rot.text

    # 3. Live health check (/api/method/frappe.auth.get_logged_user)
    ok_hc = client.post(f"/api/v1/connections/{conn_id}/health-check", headers=headers, json={})
    assert ok_hc.status_code == 200, ok_hc.text
    assert ok_hc.json()["healthy"] is True
    assert ok_hc.json()["http_status"] == 200

    # 4. Live capability discovery (read-only)
    disc = client.post(
        f"/api/v1/connections/{conn_id}/discover",
        headers=headers,
        json={"metadata_path": "/api/resource/Supplier"},
    )
    assert disc.status_code == 200, disc.text
    caps = {c["resource_name"]: c for c in disc.json()["capabilities"]}
    assert {"vendors", "products", "purchase_orders", "goods_receipts"}.issubset(caps.keys())
    for res_name in ("vendors", "products", "purchase_orders", "goods_receipts"):
        assert caps[res_name]["supports_read"] is True
        assert caps[res_name]["supports_write"] is False

    # 6. Live read-only retrieval across all 4 DocTypes (limit_page_length=1; empty lists are valid 200s)
    for op_name in ("list_vendors", "list_products", "list_purchase_orders", "list_goods_receipts"):
        exec_resp = client.post(
            f"/api/v1/connections/{conn_id}/execute",
            headers=headers,
            json={
                "resource_name": op_name,
                "query_params": {"limit_page_length": 1},
                "paginate": False,
            },
        )
        assert exec_resp.status_code == 200, f"{op_name} failed: {exec_resp.text}"
        body = exec_resp.json()
        assert body["status_code"] == 200
        assert isinstance(body.get("items"), list)
