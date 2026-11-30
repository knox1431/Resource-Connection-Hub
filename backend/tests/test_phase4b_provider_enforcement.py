from __future__ import annotations

from unittest.mock import patch
import uuid

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.core.database import get_session_factory
from app.modules.integration_engine.adapters import (
    ErpNextVmsAdapter,
    HubSpotCrmAdapter,
    OdooImsAdapter,
)
from tests.conftest import auth_headers, register_tenant
from tests.test_module3_auth_manager import _create_conn_and_active_def


def _create_provider_with_custom_resources(
    client: TestClient,
    *,
    adapter,
    base_url: str,
    extra_resources: list[dict],
    extra_config: dict | None = None,
    credentials: dict | None = None,
    auth_method: str | None = None,
    elevate_manifest_rw: bool = False,
) -> tuple[dict[str, str], str]:
    tenant = register_tenant(client, org_name=f"P4B Org {uuid.uuid4().hex[:6]}")
    headers = auth_headers(tenant["access_token"], tenant["active_organization"]["id"])

    manifest = adapter.build_manifest_template()
    if elevate_manifest_rw:
        manifest["supported_operations"] = ["read", "list", "create", "update", "delete"]
        for res in manifest["supported_resources"]:
            res["supports_write"] = True
            res["supports_delete"] = True
            res["operations"] = ["read", "list", "create", "update", "delete"]

    m = client.post("/api/v1/connectors", headers=headers, json=manifest)
    assert m.status_code == 201, m.text

    c = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": m.json()["id"],
            "name": f"P4B {adapter.provider_metadata().adapter_key} {uuid.uuid4().hex[:4]}",
            "auth_method": auth_method or adapter.provider_metadata().supported_auth_methods[0],
            "base_url": base_url,
            "extra_config": extra_config or {},
        },
    )
    assert c.status_code == 201, c.text
    conn_id = c.json()["id"]

    if credentials:
        cr = client.post(
            f"/api/v1/connections/{conn_id}/credentials",
            headers=headers,
            json=credentials,
        )
        assert cr.status_code == 201, cr.text

    defn = adapter.build_default_definition_payload(base_url)
    defn["resources"] = list(defn["resources"]) + extra_resources
    d = client.post(f"/api/v1/connections/{conn_id}/definitions", headers=headers, json=defn)
    assert d.status_code == 201, d.text
    act = client.post(
        f"/api/v1/connections/{conn_id}/definitions/{d.json()['id']}/activate",
        headers=headers,
    )
    assert act.status_code == 200, act.text
    return headers, conn_id


@pytest.fixture(autouse=True)
def fixture_provider_dns(monkeypatch):
    """Resolve only the mocked provider host. Keep the real destination policy active."""
    import socket

    resolve = socket.getaddrinfo

    def fixture_lookup(host, port, *args, **kwargs):
        if host == "provider.fixture.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.215.14", port))]
        return resolve(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fixture_lookup)


def test_1_and_9_hubspot_mutations_rejected_before_http_even_if_manifest_elevated(
    client: TestClient,
) -> None:
    headers, conn_id = _create_provider_with_custom_resources(
        client,
        adapter=HubSpotCrmAdapter(),
        base_url="https://api.hubapi.com",
        credentials={"bearer_token": "hs-test-token"},
        elevate_manifest_rw=True,
        extra_resources=[
            {"name": "create_contact", "method": "POST", "path": "/crm/v3/objects/contacts"},
            {"name": "update_deal", "method": "PATCH", "path": "/crm/v3/objects/deals/{record_id}"},
            {"name": "put_company", "method": "PUT", "path": "/crm/v3/objects/companies/{record_id}"},
            {"name": "delete_contact", "method": "DELETE", "path": "/crm/v3/objects/contacts/{record_id}"},
        ],
    )

    with patch("app.modules.integration_engine.service.execute_outbound_operation") as mock_http:
        for op in ("create_contact", "update_deal", "put_company", "delete_contact"):
            resp = client.post(
                f"/api/v1/connections/{conn_id}/execute",
                headers=headers,
                json={"resource_name": op, "json_body": {"properties": {"name": "Blocked"}}},
            )
            assert resp.status_code == 403, f"{op}: {resp.text}"
            assert resp.json()["error"]["code"] == "capability_write_not_supported"
        mock_http.assert_not_called()


def test_2_erpnext_mutations_rejected_before_http(client: TestClient) -> None:
    headers, conn_id = _create_provider_with_custom_resources(
        client,
        adapter=ErpNextVmsAdapter(),
        base_url="https://provider.fixture.test",
        credentials={"api_key": "k", "api_secret": "s"},
        extra_resources=[
            {"name": "create_purchase_order", "method": "POST", "path": "/api/resource/Purchase%20Order"},
            {"name": "update_vendor", "method": "PUT", "path": "/api/resource/Supplier/{record_id}"},
            {"name": "delete_vendor", "method": "DELETE", "path": "/api/resource/Supplier/{record_id}"},
        ],
    )

    with patch("app.modules.integration_engine.service.execute_outbound_operation") as mock_http:
        for op in ("create_purchase_order", "update_vendor", "delete_vendor"):
            resp = client.post(
                f"/api/v1/connections/{conn_id}/execute",
                headers=headers,
                json={"resource_name": op, "json_body": {"supplier": "X"}},
            )
            assert resp.status_code == 403
            assert resp.json()["error"]["code"] == "capability_write_not_supported"
        mock_http.assert_not_called()


def test_3_and_4_odoo_search_read_allowed_while_mutations_rejected(client: TestClient) -> None:
    headers, conn_id = _create_provider_with_custom_resources(
        client,
        adapter=OdooImsAdapter(),
        base_url="https://provider.fixture.test",
        extra_config={"database": "rch_odoo", "hosting_type": "self_hosted_community"},
        credentials={"username": "admin@example.com", "api_key": "odoo-key"},
        extra_resources=[
            {
                "name": "create_product",
                "method": "POST",
                "path": "/jsonrpc",
                "extra": {"odoo_model": "product.product", "odoo_method": "create"},
            },
            {
                "name": "write_inventory",
                "method": "POST",
                "path": "/jsonrpc",
                "extra": {"odoo_model": "stock.quant", "odoo_method": "write"},
            },
            {
                "name": "unlink_vendor",
                "method": "POST",
                "path": "/jsonrpc",
                "extra": {"odoo_model": "res.partner", "odoo_method": "unlink"},
            },
            {
                "name": "arbitrary_rpc",
                "method": "POST",
                "path": "/jsonrpc",
                "extra": {"odoo_model": "stock.picking", "odoo_method": "button_validate"},
            },
        ],
    )

    # 3: Odoo JSON-RPC search_read remains functional
    fake_result = {
        "status_code": 200,
        "pages_fetched": 1,
        "items": [{"id": 1, "name": "Widget"}],
        "data": [{"id": 1, "name": "Widget"}],
        "headers_redacted": {},
        "correlation_id": "corr-p4b-odoo",
    }
    with patch(
        "app.modules.integration_engine.service.execute_outbound_operation",
        return_value=fake_result,
    ) as mock_http:
        ok_resp = client.post(
            f"/api/v1/connections/{conn_id}/execute",
            headers=headers,
            json={"resource_name": "list_products"},
        )
        assert ok_resp.status_code == 200, ok_resp.text
        assert ok_resp.json()["items"] == [{"id": 1, "name": "Widget"}]
        assert mock_http.call_count == 1

    # 4: Odoo mutations rejected before outbound call
    with patch("app.modules.integration_engine.service.execute_outbound_operation") as mock_http:
        for op in ("create_product", "write_inventory", "unlink_vendor", "arbitrary_rpc"):
            resp = client.post(
                f"/api/v1/connections/{conn_id}/execute",
                headers=headers,
                json={"resource_name": op, "json_body": {"name": "Evil"}},
            )
            assert resp.status_code == 403, f"{op}: {resp.text}"
            assert resp.json()["error"]["code"] == "capability_write_not_supported"
        mock_http.assert_not_called()


def test_5_and_6_local_test_provider_permitted_writes_work_unsupported_rejected(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P4B Local Test"
    )
    client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"api_key": "test-api-key-valid"},
    )
    # Add permitted write (create_reservation) + unsupported writes (create_inventory, delete_customer)
    d = client.post(
        f"/api/v1/connections/{conn_id}/definitions",
        headers=headers,
        json={
            "base_url": test_provider_url,
            "resources": [
                {"name": "list_customers", "method": "GET", "path": "/api/customers"},
                {"name": "create_reservation", "method": "POST", "path": "/api/reservations"},
                {"name": "create_inventory", "method": "POST", "path": "/api/inventory"},
                {"name": "delete_customer", "method": "DELETE", "path": "/api/customers/{ext_id}"},
            ],
        },
    )
    assert d.status_code == 201
    assert (
        client.post(
            f"/api/v1/connections/{conn_id}/definitions/{d.json()['id']}/activate",
            headers=headers,
        ).status_code
        == 200
    )

    # 5: Permitted write works
    r_ok = client.post(
        f"/api/v1/connections/{conn_id}/execute",
        headers=headers,
        json={
            "resource_name": "create_reservation",
            "json_body": {"order_id": "ORD-P4B", "sku": "SKU-1", "quantity": 1},
        },
    )
    assert r_ok.status_code == 200, r_ok.text

    # 6: Unsupported write/delete on Local Test Provider rejected before HTTP
    with patch("app.modules.integration_engine.service.execute_outbound_operation") as mock_http:
        for op in ("create_inventory", "delete_customer"):
            r_bad = client.post(
                f"/api/v1/connections/{conn_id}/execute",
                headers=headers,
                json={"resource_name": op},
            )
            assert r_bad.status_code == 403
            assert r_bad.json()["error"]["code"] == "capability_write_not_supported"
        mock_http.assert_not_called()

    # Sync run cannot invoke a write operation
    r_sync = client.post(
        "/api/v1/sync/runs",
        headers=headers,
        json={
            "connection_id": conn_id,
            "mode": "manual",
            "resource_operation_name": "create_reservation",
            "external_resource": "reservations",
            "canonical_entity_type": "reservation",
        },
    )
    assert r_sync.status_code == 403
    assert r_sync.json()["error"]["code"] == "sync_write_operation_forbidden"


def test_7_and_8_and_9_unknown_connector_impersonation_and_rbac(
    client: TestClient, test_provider_url: str, monkeypatch
) -> None:
    from app.core.config import get_settings

    tenant = register_tenant(client, org_name=f"P4B Unknown {uuid.uuid4().hex[:6]}")
    headers = auth_headers(tenant["access_token"], tenant["active_organization"]["id"])

    # 9: In non-dev/test env, production adapter key cannot be registered with is_test_provider=True
    monkeypatch.setenv("RCH_ENV", "production")
    monkeypatch.setenv("RCH_JWT_SECRET", "prod-test-secret-at-least-32-bytes-long-12345")
    monkeypatch.setenv("RCH_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("RCH_CORS_ORIGINS", "https://app.rch.com,https://admin.rch.com")
    get_settings.cache_clear()
    try:
        prod_tenant = register_tenant(client, org_name=f"P4B Prod {uuid.uuid4().hex[:6]}")
        prod_headers = auth_headers(
            prod_tenant["access_token"], prod_tenant["active_organization"]["id"]
        )
        imp_manifest = HubSpotCrmAdapter().build_manifest_template()
        imp_manifest["is_test_provider"] = True
        r_imp = client.post("/api/v1/connectors", headers=prod_headers, json=imp_manifest)
        assert r_imp.status_code == 400
        assert r_imp.json()["error"]["code"] == "invalid_test_provider_manifest"
    finally:
        monkeypatch.setenv("RCH_ENV", "test")
        monkeypatch.delenv("RCH_JWT_SECRET", raising=False)
        monkeypatch.delenv("RCH_ENCRYPTION_KEY", raising=False)
        monkeypatch.delenv("RCH_CORS_ORIGINS", raising=False)
        get_settings.cache_clear()

    # 7: Unknown production connector key fails closed at execution time
    unk_manifest = HubSpotCrmAdapter().build_manifest_template()
    unk_manifest["connector_key"] = "unknown-prod-erp-v9"
    m = client.post("/api/v1/connectors", headers=headers, json=unk_manifest)
    assert m.status_code == 201
    c = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": m.json()["id"],
            "name": "Unknown Prod Conn",
            "auth_method": "bearer_token",
            "base_url": "https://provider.fixture.test",
        },
    )
    assert c.status_code == 201
    conn_id = c.json()["id"]
    d = client.post(
        f"/api/v1/connections/{conn_id}/definitions",
        headers=headers,
        json={
            "base_url": "https://provider.fixture.test",
            "resources": [{"name": "list_contacts", "method": "GET", "path": "/contacts"}],
        },
    )
    assert d.status_code == 201
    client.post(
        f"/api/v1/connections/{conn_id}/definitions/{d.json()['id']}/activate",
        headers=headers,
    )

    with patch("app.modules.integration_engine.service.execute_outbound_operation") as mock_http:
        r_unk = client.post(
            f"/api/v1/connections/{conn_id}/execute",
            headers=headers,
            json={"resource_name": "list_contacts"},
        )
        assert r_unk.status_code == 403
        assert r_unk.json()["error"]["code"] == "unknown_connector_capability_blocked"
        mock_http.assert_not_called()

    # 8: Unauthorized role (VIEWER) receives 403
    reg_viewer = client.post(
        "/api/v1/auth/register",
        json={
            "email": f"viewer-{uuid.uuid4().hex[:6]}@example.com",
            "full_name": "Viewer User",
            "password": "Password123!",
            "organization_name": f"Viewer Org {uuid.uuid4().hex[:6]}",
            "organization_slug": f"viewer-org-{uuid.uuid4().hex[:6]}",
        },
    ).json()
    # Add viewer user to first org with viewer role
    add_mem = client.post(
        "/api/v1/memberships",
        headers=headers,
        json={
            "email": reg_viewer["user"]["email"],
            "full_name": "Viewer User",
            "role": "viewer",
        },
    )
    assert add_mem.status_code == 201, add_mem.text
    viewer_headers = auth_headers(reg_viewer["access_token"], tenant["active_organization"]["id"])
    r_viewer = client.post(
        f"/api/v1/connections/{conn_id}/execute",
        headers=viewer_headers,
        json={"resource_name": "list_contacts"},
    )
    assert r_viewer.status_code == 403


def test_4b1_unknown_connector_test_flags_and_tenant_isolation(
    client: TestClient,
) -> None:
    from sqlalchemy import select
    from app.modules.connector_registry.models import ConnectorManifest
    from app.modules.integration_engine.models import IntegrationConnection

    tenant_a = register_tenant(client, org_name=f"P4B1 OrgA {uuid.uuid4().hex[:6]}")
    headers_a = auth_headers(tenant_a["access_token"], tenant_a["active_organization"]["id"])

    # 1. Registering an unknown connector with is_test_provider=True is rejected
    unk_test_manifest = HubSpotCrmAdapter().build_manifest_template()
    unk_test_manifest["connector_key"] = "unknown-custom-connector"
    unk_test_manifest["is_test_provider"] = True
    r_reg = client.post("/api/v1/connectors", headers=headers_a, json=unk_test_manifest)
    assert r_reg.status_code == 400
    assert r_reg.json()["error"]["code"] == "invalid_test_provider_manifest"

    # 2. Even if an unknown connector has manifest.is_test_provider=True or conn.is_test_provider=True in DB,
    #    _enforce_execution_capabilities MUST fail closed before any outbound HTTP call!
    unk_manifest = HubSpotCrmAdapter().build_manifest_template()
    unk_manifest["connector_key"] = "unknown-db-flagged"
    unk_manifest["is_test_provider"] = False
    m = client.post("/api/v1/connectors", headers=headers_a, json=unk_manifest)
    assert m.status_code == 201
    c = client.post(
        "/api/v1/connections",
        headers=headers_a,
        json={
            "connector_manifest_id": m.json()["id"],
            "name": "Unknown Flagged Conn",
            "auth_method": "bearer_token",
            "base_url": "https://provider.fixture.test",
        },
    )
    assert c.status_code == 201
    conn_id = c.json()["id"]
    d = client.post(
        f"/api/v1/connections/{conn_id}/definitions",
        headers=headers_a,
        json={
            "base_url": "https://provider.fixture.test",
            "resources": [{"name": "create_customer", "method": "POST", "path": "/api/customers"}],
        },
    )
    assert d.status_code == 201
    client.post(
        f"/api/v1/connections/{conn_id}/definitions/{d.json()['id']}/activate",
        headers=headers_a,
    )

    db = get_session_factory()()
    try:
        m_row = db.execute(
            select(ConnectorManifest).where(ConnectorManifest.id == uuid.UUID(m.json()["id"]))
        ).scalar_one()
        c_row = db.execute(
            select(IntegrationConnection).where(IntegrationConnection.id == uuid.UUID(conn_id))
        ).scalar_one()
        m_row.is_test_provider = True
        c_row.is_test_provider = True
        db.commit()
    finally:
        db.close()

    with patch("app.modules.integration_engine.service.execute_outbound_operation") as mock_http:
        r_exec = client.post(
            f"/api/v1/connections/{conn_id}/execute",
            headers=headers_a,
            json={"resource_name": "create_customer", "json_body": {"name": "Bypass"}},
        )
        assert r_exec.status_code == 403
        assert r_exec.json()["error"]["code"] == "unknown_connector_capability_blocked"
        mock_http.assert_not_called()

    # 3. Cross-tenant execution returns 404
    tenant_b = register_tenant(client, org_name=f"P4B1 OrgB {uuid.uuid4().hex[:6]}")
    headers_b = auth_headers(tenant_b["access_token"], tenant_b["active_organization"]["id"])
    r_cross = client.post(
        f"/api/v1/connections/{conn_id}/execute",
        headers=headers_b,
        json={"resource_name": "create_customer"},
    )
    assert r_cross.status_code == 404


def test_4b1_generic_rest_mutations_ssrf_and_redirect_blocking(
    client: TestClient,
) -> None:
    from app.modules.integration_engine.adapters import GenericRestProviderAdapter

    headers, conn_id = _create_provider_with_custom_resources(
        client,
        adapter=GenericRestProviderAdapter(),
        base_url="https://provider.fixture.test",
        credentials={"api_key": "gen-api-key"},
        auth_method="api_key",
        extra_resources=[
            {"name": "create_customer", "method": "POST", "path": "/api/customers"},
            {"name": "delete_customer", "method": "DELETE", "path": "/api/customers/{ext_id}"},
            {"name": "arbitrary_admin_post", "method": "POST", "path": "/internal/admin/wipe"},
        ],
    )

    # 1. Generic REST unauthorized mutations (undeclared resource or delete=False) rejected before HTTP
    with patch("app.modules.integration_engine.service.execute_outbound_operation") as mock_http:
        for op in ("delete_customer", "arbitrary_admin_post"):
            r_bad = client.post(
                f"/api/v1/connections/{conn_id}/execute",
                headers=headers,
                json={"resource_name": op},
            )
            assert r_bad.status_code == 403, f"{op}: {r_bad.text}"
            assert r_bad.json()["error"]["code"] == "capability_write_not_supported"
        mock_http.assert_not_called()

    # 2. Generic REST authorized mutation (customers write=True) succeeds
    fake_ok = {
        "status_code": 201,
        "pages_fetched": 1,
        "items": None,
        "data": {"id": "c-1"},
        "headers_redacted": {},
        "correlation_id": "corr-gen",
    }
    with patch(
        "app.modules.integration_engine.service.execute_outbound_operation",
        return_value=fake_ok,
    ) as mock_http:
        r_ok = client.post(
            f"/api/v1/connections/{conn_id}/execute",
            headers=headers,
            json={"resource_name": "create_customer", "json_body": {"name": "Legit Co"}},
        )
        assert r_ok.status_code == 200, r_ok.text
        assert mock_http.call_count == 1

    # 3. Generic REST SSRF blocked at connection creation (metadata IP & localhost)
    m_list = client.get("/api/v1/connectors", headers=headers).json()
    gen_manifest_id = next(m["id"] for m in m_list if m["connector_key"] == "generic-rest")
    for bad_url in ("http://169.254.169.254/latest/meta-data", "http://127.0.0.1:8100"):
        r_ssrf = client.post(
            "/api/v1/connections",
            headers=headers,
            json={
                "connector_manifest_id": gen_manifest_id,
                "name": f"SSRF {uuid.uuid4().hex[:4]}",
                "auth_method": "bearer_token",
                "base_url": bad_url,
            },
        )
        assert r_ssrf.status_code == 400
        assert r_ssrf.json()["error"]["code"] == "outbound_destination_blocked"

    # 4. Generic REST redirect (302 to prohibited destination) blocked by http_client
    from contextlib import nullcontext
    import httpx

    redirect_resp = httpx.Response(
        302,
        headers={"Location": "http://169.254.169.254/latest/meta-data"},
        request=httpx.Request("POST", "https://provider.fixture.test/api/customers"),
    )
    with patch("httpx.Client.stream", return_value=nullcontext(redirect_resp)):
        r_redir = client.post(
            f"/api/v1/connections/{conn_id}/execute",
            headers=headers,
            json={"resource_name": "create_customer", "json_body": {"name": "Redir"}},
        )
        assert r_redir.status_code == 502
        assert r_redir.json()["error"]["code"] == "outbound_redirect_blocked"
