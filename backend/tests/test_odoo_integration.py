"""Stage 3C Odoo 18 Community IMS Provider Integration Tests.

Separates deterministic mocked JSON-RPC tests from controlled live read-only
verification against the local Odoo 18 Community instance (oswar_test).
"""
from __future__ import annotations

import json
import os
import pathlib
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.errors import RCHError
from app.modules.integration_engine.adapters import get_provider_adapter
from app.modules.integration_engine.http_client import execute_outbound_operation
from tests.conftest import auth_headers, register_tenant


def _load_odoo_env_from_env_or_local() -> tuple[str | None, str | None, str]:
    api_key = os.environ.get("ODOO_API_KEY")
    username = os.environ.get("ODOO_USERNAME")
    env_file = pathlib.Path(__file__).resolve().parents[2] / ".env.local"
    if env_file.exists():
        for raw in env_file.read_text(encoding="utf-8").splitlines():
            s = raw.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            key_name = k.strip()
            val = v.strip().strip('"').strip("'")
            if key_name == "ODOO_API_KEY" and not api_key and val:
                api_key = val
            elif key_name == "ODOO_USERNAME" and not username and val:
                username = val
    return api_key, username, "http://localhost:8069"


def _setup_odoo_connection(
    client: TestClient,
    *,
    org_name: str,
    base_url: str,
    database: str,
    username: str,
    api_key: str,
    hosting_type: str = "self_hosted_community",
) -> tuple[dict[str, str], str]:
    tenant = register_tenant(client, org_name=org_name)
    headers = auth_headers(tenant["access_token"], tenant["active_organization"]["id"])

    adapter = get_provider_adapter("odoo-ims")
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
        patch("app.modules.integration_engine.ssrf.validate_outbound_url", side_effect=lambda url, **kw: url),
    ):
        conn_resp = client.post(
            "/api/v1/connections",
            headers=headers,
            json={
                "connector_manifest_id": manifest_id,
                "name": f"{org_name} Odoo",
                "auth_method": "api_key",
                "base_url": base_url,
                "extra_config": {"database": database, "hosting_type": hosting_type},
            },
        )
        assert conn_resp.status_code == 201, conn_resp.text
        conn_id = conn_resp.json()["id"]

        cred_resp = client.post(
            f"/api/v1/connections/{conn_id}/credentials",
            headers=headers,
            json={"username": username, "api_key": api_key},
        )
        assert cred_resp.status_code == 201, cred_resp.text
        assert api_key not in cred_resp.text

        def_resp = client.post(
            f"/api/v1/connections/{conn_id}/definitions/from-adapter",
            headers=headers,
            json={"activate": True},
        )
        assert def_resp.status_code == 201, def_resp.text
        assert def_resp.json()["status"] == "active"
    return headers, conn_id


# ============================================================================
# 1. Mocked Unit & Integration Tests
# ============================================================================


def test_odoo_config_and_credential_validation() -> None:
    adapter = get_provider_adapter("odoo-ims")
    assert adapter is not None

    bad_plan = adapter.validate_configuration(
        base_url="https://demo.odoo.com",
        auth_method="api_key",
        extra_config={"database": "demo", "hosting_type": "odoo_online_standard"},
    )
    assert bad_plan.valid is False

    good_cfg = adapter.validate_configuration(
        base_url="https://odoo.acme.example.com",
        auth_method="api_key",
        extra_config={"database": "acme_prod", "hosting_type": "self_hosted_community"},
    )
    assert good_cfg.valid is True

    bad_cred = adapter.validate_credentials(
        auth_method="api_key",
        credential_payload={"api_key": "only-key"},
    )
    assert bad_cred.valid is False
    assert "only-key" not in json.dumps(bad_cred.redacted_summary)

    good_cred = adapter.validate_credentials(
        auth_method="api_key",
        credential_payload={"username": "ops@acme.example.com", "api_key": "odoo-secret-key"},
    )
    assert good_cred.valid is True
    assert "odoo-secret-key" not in json.dumps(good_cred.redacted_summary)


def test_odoo_mocked_auth_errors_and_timeouts(client: TestClient) -> None:
    headers, conn_id = _setup_odoo_connection(
        client,
        org_name="Odoo Mock Error Org",
        base_url="https://odoo.mock.example.com",
        database="mock_db",
        username="ops@mock.example.com",
        api_key="bad-odoo-key",
    )

    orig_send = httpx.Client.send

    def _mock_access_err(self, request: httpx.Request, **kwargs):
        if request.url.host == "testserver":
            return orig_send(self, request, **kwargs)
        body = json.loads(request.content.decode("utf-8"))
        if body["params"]["service"] == "common":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": 2})
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "error": {
                    "code": 200,
                    "message": "Odoo Server Error",
                    "data": {"name": "odoo.exceptions.AccessError", "message": "Sorry, you are not allowed to access this document."},
                },
            },
        )

    with (
        patch("app.modules.integration_engine.ssrf.validate_outbound_url", side_effect=lambda url, **kw: url),
        patch("httpx.Client.send", autospec=True, side_effect=_mock_access_err),
    ):
        exec_403 = client.post(
            f"/api/v1/connections/{conn_id}/execute",
            headers=headers,
            json={"resource_name": "list_products", "query_params": {"limit": 1}, "paginate": False},
        )
        assert exec_403.status_code == 502, exec_403.text
        assert exec_403.json()["error"]["category"] == "authorization_error"

    def _mock_denied(self, request: httpx.Request, **kwargs):
        if request.url.host == "testserver":
            return orig_send(self, request, **kwargs)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": False})

    with (
        patch("app.modules.integration_engine.ssrf.validate_outbound_url", side_effect=lambda url, **kw: url),
        patch("httpx.Client.send", autospec=True, side_effect=_mock_denied),
    ):
        hc = client.post(f"/api/v1/connections/{conn_id}/health-check", headers=headers, json={})
        assert hc.status_code == 200
        assert hc.json()["healthy"] is False
        assert hc.json()["error_category"] == "authentication_error"

    def _mock_timeout(self, request: httpx.Request, **kwargs):
        if request.url.host == "testserver":
            return orig_send(self, request, **kwargs)
        raise httpx.ReadTimeout("Timed out waiting for Odoo")

    with (
        patch("app.modules.integration_engine.ssrf.validate_outbound_url", side_effect=lambda url, **kw: url),
        patch("httpx.Client.send", autospec=True, side_effect=_mock_timeout),
    ):
        hc_to = client.post(f"/api/v1/connections/{conn_id}/health-check", headers=headers, json={})
        assert hc_to.status_code == 200
        assert hc_to.json()["healthy"] is False
        assert hc_to.json()["error_category"] == "timeout"


def test_odoo_mocked_models_pagination_missing_fields_and_empty() -> None:
    adapter = get_provider_adapter("odoo-ims")
    assert adapter is not None
    definition = adapter.build_default_definition_payload("https://odoo.mock.example.com")
    by_name = {r["name"]: r for r in definition["resources"]}
    auth_h, auth_q = adapter.build_auth_headers_and_query(
        auth_method="api_key",
        secrets_dict={"username": "ops@mock.example.com", "api_key": "mock-key"},
        metadata_safe={},
        extra_config={"database": "mock_db"},
    )

    def _mock_send(request: httpx.Request, **kwargs):
        body = json.loads(request.content.decode("utf-8"))
        svc = body["params"]["service"]
        method = body["params"]["method"]
        args = body["params"]["args"]
        if svc == "common" and method == "login":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": 7})

        model = args[3]
        orm_method = args[4]
        kw = args[6] if len(args) > 6 else {}

        if model == "product.product" and orm_method == "search_read":
            offset = kw.get("offset", 0)
            if offset == 0:
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": [{"id": 1, "name": "Prod 1"}, {"id": 2, "name": "Prod 2"}]})
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": [{"id": 3, "name": "Prod 3"}]})
        if model == "product.product" and orm_method == "read":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": [{"id": 1, "name": "Prod 1"}]})
        if model == "stock.quant" and orm_method == "search_read":
            # Omit available_quantity to verify adapter computes quantity - reserved_quantity
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": [{"id": 10, "product_id": [1, "Prod 1"], "location_id": [8, "WH/Stock"], "quantity": 12.0, "reserved_quantity": 3.0}]})
        if model == "stock.location":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": [{"id": 8, "complete_name": "WH/Stock", "usage": "internal"}]})
        if model == "res.partner":
            # Simulate missing field error on first attempt, then fallback to ["id", "name"]
            if len(kw.get("fields", [])) > 2:
                return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "error": {"data": {"name": "odoo.exceptions.ValidationError", "message": "Invalid field 'supplier_rank' on model 'res.partner'"}}})
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": [{"id": 15, "name": "Vendor A"}]})
        if model == "purchase.order":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": []})
        if model == "stock.picking":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": [{"id": 9, "name": "WH/IN/00001", "state": "done"}]})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": []})

    with (
        patch("app.modules.integration_engine.ssrf.validate_outbound_url", side_effect=lambda url, **kw: url),
        patch("httpx.Client.send", side_effect=_mock_send),
    ):
        # Paginated product.product (2 pages)
        prods = execute_outbound_operation(
            connection_id="odoo-mock",
            base_url="https://odoo.mock.example.com",
            resource=by_name["list_products"],
            default_headers=definition["default_headers"],
            default_query_params={},
            auth_headers=auth_h,
            auth_query_params=auth_q,
            path_params={},
            query_params={"limit": 2},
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
            extra_config={"database": "mock_db"},
        )
        assert prods["pages_fetched"] == 2
        assert [p["id"] for p in prods["items"]] == [1, 2, 3]

        # stock.quant calculates available_quantity = 12 - 3 = 9.0
        inv = execute_outbound_operation(
            connection_id="odoo-mock",
            base_url="https://odoo.mock.example.com",
            resource=by_name["list_inventory"],
            default_headers=definition["default_headers"],
            default_query_params={},
            auth_headers=auth_h,
            auth_query_params=auth_q,
            path_params={},
            query_params={"limit": 5},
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
            extra_config={"database": "mock_db"},
        )
        assert inv["items"][0]["available_quantity"] == 9.0

        # Missing optional field fallback on res.partner + empty purchase.order
        vendors = execute_outbound_operation(
            connection_id="odoo-mock",
            base_url="https://odoo.mock.example.com",
            resource=by_name["list_vendors"],
            default_headers=definition["default_headers"],
            default_query_params={},
            auth_headers=auth_h,
            auth_query_params=auth_q,
            path_params={},
            query_params={"limit": 5},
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
            extra_config={"database": "mock_db"},
        )
        assert vendors["items"][0]["name"] == "Vendor A"

        pos = execute_outbound_operation(
            connection_id="odoo-mock",
            base_url="https://odoo.mock.example.com",
            resource=by_name["list_purchase_orders"],
            default_headers=definition["default_headers"],
            default_query_params={},
            auth_headers=auth_h,
            auth_query_params=auth_q,
            path_params={},
            query_params={"limit": 5},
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
            extra_config={"database": "mock_db"},
        )
        assert pos["items"] == []


def test_odoo_mocked_discovery_and_missing_permissions(client: TestClient) -> None:
    headers, conn_id = _setup_odoo_connection(
        client,
        org_name="Odoo Mock Discovery Org",
        base_url="https://odoo.mock.example.com",
        database="mock_db",
        username="ops@mock.example.com",
        api_key="mock-key",
    )
    orig_send = httpx.Client.send

    def _mock_disc(self, request: httpx.Request, **kwargs):
        if request.url.host == "testserver":
            return orig_send(self, request, **kwargs)
        body = json.loads(request.content.decode("utf-8"))
        if body["params"]["service"] == "common":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": 2})
        model = body["params"]["args"][3]
        if model == "purchase.order":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "error": {"data": {"name": "odoo.exceptions.AccessError", "message": "Forbidden"}}})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"id": {"type": "integer", "readonly": True}, "name": {"type": "char", "required": True}}})

    with (
        patch("app.modules.capability_discovery.service.validate_outbound_url", side_effect=lambda url, **kw: url),
        patch("httpx.Client.send", autospec=True, side_effect=_mock_disc),
    ):
        disc = client.post(f"/api/v1/connections/{conn_id}/discover", headers=headers, json={"metadata_path": "/jsonrpc"})
        assert disc.status_code == 200, disc.text
        caps = {c["resource_name"]: c for c in disc.json()["capabilities"]}
        assert set(caps.keys()) == {"products", "inventory", "locations", "vendors", "purchase_orders", "goods_receipts"}
        assert caps["products"]["supports_read"] is True
        assert caps["products"]["supports_write"] is False
        assert caps["purchase_orders"]["discovery_source"] == "missing_scopes"


def test_odoo_security_encryption_redaction_tenant_isolation_and_ssrf(client: TestClient) -> None:
    headers_a, conn_a = _setup_odoo_connection(
        client,
        org_name="Odoo Tenant A",
        base_url="https://odoo-a.mock.example.com",
        database="db_a",
        username="ops@a.example.com",
        api_key="tenant-a-odoo-secret",
    )
    tenant_b = register_tenant(client, org_name="Odoo Tenant B")
    headers_b = auth_headers(tenant_b["access_token"], tenant_b["active_organization"]["id"])

    creds_a = client.get(f"/api/v1/connections/{conn_a}/credentials", headers=headers_a)
    assert creds_a.status_code == 200
    assert "tenant-a-odoo-secret" not in creds_a.text

    assert client.get(f"/api/v1/connections/{conn_a}", headers=headers_b).status_code == 404

    manifest_id = client.get("/api/v1/connectors", headers=headers_a).json()[0]["id"]
    ssrf_resp = client.post(
        "/api/v1/connections",
        headers=headers_a,
        json={
            "connector_manifest_id": manifest_id,
            "name": "Blocked SSRF Odoo",
            "auth_method": "api_key",
            "base_url": "https://169.254.169.254",
            "extra_config": {"database": "x", "hosting_type": "self_hosted_community"},
        },
    )
    assert ssrf_resp.status_code == 400
    assert ssrf_resp.json()["error"]["category"] == "ssrf_blocked"


# ============================================================================
# 2. Controlled Live Read-Only Odoo 18 Community Verification
# ============================================================================


def test_live_odoo18_connectivity_models_pagination_and_discovery(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.environ.get("RCH_RUN_LIVE_ODOO_TESTS") != "1":
        pytest.skip("Set RCH_RUN_LIVE_ODOO_TESTS=1 to opt in to the local Odoo integration test")
    api_key, username, base_url = _load_odoo_env_from_env_or_local()
    if not api_key or not username:
        pytest.skip("ODOO_API_KEY / ODOO_USERNAME not configured locally")

    # Safely allow local loopback for controlled localhost:8069 test instance only
    monkeypatch.setenv("RCH_ALLOW_LOOPBACK_TEST_PROVIDER", "true")
    monkeypatch.setenv("RCH_ALLOWED_TEST_HOSTS", "localhost,127.0.0.1")
    get_settings.cache_clear()
    try:
        tenant = register_tenant(client, org_name="Odoo 18 Live Verify Org")
        headers = auth_headers(tenant["access_token"], tenant["active_organization"]["id"])
        adapter = get_provider_adapter("odoo-ims")
        assert adapter is not None

        manifest_payload = adapter.build_manifest_template()
        manifest_payload["is_test_provider"] = True
        m_resp = client.post("/api/v1/connectors", headers=headers, json=manifest_payload)
        assert m_resp.status_code == 201
        manifest_id = m_resp.json()["id"]

        c_resp = client.post(
            "/api/v1/connections",
            headers=headers,
            json={
                "connector_manifest_id": manifest_id,
                "name": "Odoo 18 Local (oswar_test)",
                "auth_method": "api_key",
                "base_url": base_url,
                "extra_config": {"database": "oswar_test", "hosting_type": "self_hosted_community"},
            },
        )
        assert c_resp.status_code == 201, c_resp.text
        conn_id = c_resp.json()["id"]

        # 1. Invalid key -> authentication_error
        bad_cred = client.post(
            f"/api/v1/connections/{conn_id}/credentials",
            headers=headers,
            json={"username": username, "api_key": "invalid-odoo-key-test"},
        )
        assert bad_cred.status_code == 201
        bad_hc = client.post(f"/api/v1/connections/{conn_id}/health-check", headers=headers, json={})
        assert bad_hc.status_code == 200
        assert bad_hc.json()["healthy"] is False
        assert bad_hc.json()["error_category"] == "authentication_error"

        # 2. Rotate to live key & verify Connected health check
        rot = client.post(
            f"/api/v1/connections/{conn_id}/credentials",
            headers=headers,
            json={"username": username, "api_key": api_key},
        )
        assert rot.status_code == 201
        assert api_key not in rot.text

        ok_hc = client.post(f"/api/v1/connections/{conn_id}/health-check", headers=headers, json={})
        assert ok_hc.status_code == 200, ok_hc.text
        assert ok_hc.json()["healthy"] is True

        # 3. Generate & activate definition
        def_resp = client.post(
            f"/api/v1/connections/{conn_id}/definitions/from-adapter",
            headers=headers,
            json={"activate": True},
        )
        assert def_resp.status_code == 201, def_resp.text

        # 4. Live capability discovery (6 models, read-only)
        disc = client.post(f"/api/v1/connections/{conn_id}/discover", headers=headers, json={"metadata_path": "/jsonrpc"})
        assert disc.status_code == 200, disc.text
        caps = {c["resource_name"]: c for c in disc.json()["capabilities"]}
        assert {"products", "inventory", "locations", "vendors", "purchase_orders", "goods_receipts"}.issubset(caps.keys())
        for rname in ("products", "inventory", "locations", "vendors", "purchase_orders", "goods_receipts"):
            assert caps[rname]["supports_read"] is True
            assert caps[rname]["supports_write"] is False

        # 5. Live read-only list & single-record get across all models
        for list_op, get_op in [
            ("list_products", "get_product"),
            ("list_inventory", "get_inventory"),
            ("list_locations", None),
            ("list_vendors", "get_vendor"),
            ("list_purchase_orders", "get_purchase_order"),
            ("list_goods_receipts", "get_goods_receipt"),
        ]:
            lr = client.post(
                f"/api/v1/connections/{conn_id}/execute",
                headers=headers,
                json={"resource_name": list_op, "query_params": {"limit": 2}, "paginate": False},
            )
            assert lr.status_code == 200, f"{list_op} failed: {lr.text}"
            items = lr.json()["items"]
            assert isinstance(items, list) and len(items) >= 1
            if list_op == "list_inventory":
                assert "available_quantity" in items[0]
            if get_op:
                rec_id = str(items[0]["id"])
                gr = client.post(
                    f"/api/v1/connections/{conn_id}/execute",
                    headers=headers,
                    json={"resource_name": get_op, "path_params": {"record_id": rec_id}, "paginate": False},
                )
                assert gr.status_code == 200, f"{get_op} failed: {gr.text}"
                assert gr.json()["items"][0]["id"] == items[0]["id"]

        # 6. Live multi-page offset pagination on products (limit=2, max_pages=2)
        pag = client.post(
            f"/api/v1/connections/{conn_id}/execute",
            headers=headers,
            json={"resource_name": "list_products", "query_params": {"limit": 2}, "paginate": True, "max_pages": 2},
        )
        assert pag.status_code == 200
        assert pag.json()["pages_fetched"] == 2
        assert len(pag.json()["items"]) == 4
    finally:
        get_settings.cache_clear()
