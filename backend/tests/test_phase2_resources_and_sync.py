"""Phase 2: Resources, Catalog Sales Orders, Test Provider Goods Receipts, and Full Discovery->Mapping->Sync Tests."""
from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.modules.integration_engine.adapters import get_provider_adapter
from tests.conftest import auth_headers, register_tenant


def _create_manifest(client: TestClient, headers: dict[str, str], connector_key: str, auth_methods: list[str], rw_caps: dict):
    resp = client.post(
        "/api/v1/connectors",
        headers=headers,
        json={
            "connector_key": connector_key,
            "provider_name": f"Test {connector_key}",
            "product_name": f"Test {connector_key} Product",
            "product_version": "1.0.0",
            "connector_version": "1.0.0",
            "category": "erp",
            "auth_methods": auth_methods,
            "supported_resources": [
                {"name": k, "endpoint_path": "/graphql", "operations": ["read", "list"]}
                for k in rw_caps.keys()
            ],
            "supported_operations": ["read", "list"],
            "read_write_capabilities": rw_caps,
            "pagination_capabilities": {"strategies": ["cursor"]},
            "webhook_capabilities": {"supported": False},
            "polling_capabilities": {"supported": True},
            "rate_limit_behavior": {"requests_per_minute": 100},
        },
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()


def _mock_httpx_client(*, get_responses=None, post_responses=None):
    get_iter = iter(get_responses or [])
    post_iter = iter(post_responses or [])

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, *args, **kwargs):
            return next(get_iter)

        def post(self, *args, **kwargs):
            return next(post_iter)

    return _FakeClient


def test_local_test_provider_goods_receipts_metadata_and_app():
    adapter = get_provider_adapter("generic-local-test-provider")
    assert adapter is not None
    meta = adapter.provider_metadata()
    gr_spec = next((r for r in meta.resources if r.name == "goods_receipts"), None)
    assert gr_spec is not None
    assert gr_spec.canonical_entity_type == "goods_receipt"
    assert gr_spec.endpoint_path == "/api/goods-receipts"
    assert set(gr_spec.read_operations) >= {"read", "list"}
    assert "create" in gr_spec.write_operations

    # Verify test_provider/app.py exposes goods_receipts in /meta/schema and /api/goods-receipts
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    from test_provider.app import app as test_provider_app

    tp_client = TestClient(test_provider_app)
    schema_resp = tp_client.get("/meta/schema", headers={"X-API-Key": "test-api-key-valid"})
    assert schema_resp.status_code == 200
    resource_names = [r["name"] for r in schema_resp.json()["resources"]]
    assert "goods_receipts" in resource_names

    list_resp = tp_client.get("/api/goods-receipts", headers={"X-API-Key": "test-api-key-valid"})
    assert list_resp.status_code == 200
    assert len(list_resp.json()["items"]) >= 1
    assert list_resp.json()["items"][0]["receipt_number"] == "GR-TEST-001"


def test_canonical_sales_orders_list_and_tenant_isolation(client: TestClient):
    t1 = register_tenant(client, org_name="Orders Org 1")
    t2 = register_tenant(client, org_name="Orders Org 2")
    h1 = auth_headers(t1["access_token"])
    h2 = auth_headers(t2["access_token"])

    prod_resp = client.post(
        "/api/v1/canonical/products",
        headers=h1,
        json={"sku": "SKU-SO-1", "name": "Demo Valve", "uom": "ea", "unit_cost": "50.00", "currency": "USD"},
    )
    assert prod_resp.status_code == 201, prod_resp.text
    prod_id = prod_resp.json()["id"]

    create_resp = client.post(
        "/api/v1/canonical/sales-orders",
        headers=h1,
        json={
            "order_number": "SO-DEMO-1001",
            "status": "pending",
            "total_amount": "250.00",
            "currency": "USD",
            "lines": [{"line_number": 1, "product_id": prod_id, "sku": "SKU-SO-1", "quantity": "5", "unit_price": "50.00"}],
        },
    )
    assert create_resp.status_code == 201, create_resp.text

    list_t1 = client.get("/api/v1/canonical/sales-orders", headers=h1)
    assert list_t1.status_code == 200, list_t1.text
    assert any(r["order_number"] == "SO-DEMO-1001" for r in list_t1.json())

    list_t2 = client.get("/api/v1/canonical/sales-orders", headers=h2)
    assert list_t2.status_code == 200
    assert not any(r["order_number"] == "SO-DEMO-1001" for r in list_t2.json())


def test_graphql_full_discovery_mapping_and_sync_pipeline(client: TestClient):
    tenant = register_tenant(client, org_name="GQL Sync Org")
    headers = auth_headers(tenant["access_token"])

    manifest = _create_manifest(
        client,
        headers,
        "generic-graphql",
        ["bearer_token"],
        {"customers": {"read": True, "write": False}},
    )
    with patch("app.modules.integration_engine.service.validate_outbound_url", side_effect=lambda u, **kw: u):
        conn_resp = client.post(
            "/api/v1/connections",
            headers=headers,
            json={
                "connector_manifest_id": manifest["id"],
                "name": "GQL Sync Conn",
                "base_url": "https://gql.example.com",
                "auth_method": "bearer_token",
                "is_test_provider": False,
            },
        )
    assert conn_resp.status_code == 201, conn_resp.text
    conn_id = conn_resp.json()["id"]

    cred_resp = client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"bearer_token": "gql-secret"},
    )
    assert cred_resp.status_code in (200, 201)

    with patch("app.modules.integration_engine.service.validate_outbound_url", side_effect=lambda u, **kw: u):
        def_resp = client.post(f"/api/v1/connections/{conn_id}/definitions/from-adapter", headers=headers)
    assert def_resp.status_code in (200, 201)

    # Health check
    health_ok = MagicMock(status_code=200, json=lambda: {"data": {"__typename": "Query"}})
    with (
        patch("app.modules.auth_manager.service.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch("app.modules.auth_manager.service.httpx.Client", _mock_httpx_client(get_responses=[health_ok])),
    ):
        hc_resp = client.post(f"/api/v1/connections/{conn_id}/health-check", headers=headers, json={})
    assert hc_resp.status_code == 200, hc_resp.text

    # Discovery
    introspection_resp = MagicMock(status_code=200)
    introspection_resp.json.return_value = {
        "data": {
            "__schema": {
                "queryType": {"name": "Query", "fields": [{"name": "customers", "type": {"kind": "OBJECT", "name": "CustomerPage"}}]},
                "types": [
                    {
                        "name": "CustomerPage",
                        "kind": "OBJECT",
                        "fields": [{"name": "items", "type": {"kind": "LIST", "ofType": {"kind": "OBJECT", "name": "Customer"}}}],
                    },
                    {
                        "name": "Customer",
                        "kind": "OBJECT",
                        "fields": [
                            {"name": "id", "type": {"kind": "SCALAR", "name": "ID"}},
                            {"name": "code", "type": {"kind": "SCALAR", "name": "String"}},
                            {"name": "name", "type": {"kind": "SCALAR", "name": "String"}},
                        ],
                    },
                ],
            }
        }
    }
    with (
        patch("app.modules.capability_discovery.service.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch("app.modules.capability_discovery.service.httpx.Client", _mock_httpx_client(post_responses=[introspection_resp])),
    ):
        disc_resp = client.post(f"/api/v1/connections/{conn_id}/discover", headers=headers, json={})
    assert disc_resp.status_code == 200, disc_resp.text
    assert disc_resp.json()["capabilities"][0]["resource_name"] == "customers"

    # Mapping: create -> test -> approve -> activate
    map_resp = client.post(
        "/api/v1/mappings",
        headers=headers,
        json={
            "connection_id": conn_id,
            "external_resource": "customers",
            "canonical_entity_type": "customer",
            "rules": [
                {"source_field": "code", "target_field": "customer_code", "required": True},
                {"source_field": "name", "target_field": "name", "required": True},
            ],
        },
    )
    assert map_resp.status_code == 201, map_resp.text
    mapping_id = map_resp.json()["id"]

    test_map = client.post(
        f"/api/v1/mappings/{mapping_id}/test",
        headers=headers,
        json={"sample_payload": {"id": "EXT-GQL-1", "code": "C-GQL-1", "name": "GraphQL Customer"}},
    )
    assert test_map.status_code == 200, test_map.text
    assert test_map.json()["valid"] is True

    rev_map = client.post(
        f"/api/v1/mappings/{mapping_id}/review",
        headers=headers,
        json={"decision": "approved", "notes": "Verified for Phase 2"},
    )
    assert rev_map.status_code == 200, rev_map.text

    act_map = client.post(f"/api/v1/mappings/{mapping_id}/activate", headers=headers)
    assert act_map.status_code == 200, act_map.text

    # Trigger sync
    sync_page = MagicMock(status_code=200, content=b"{}", headers={})
    sync_page.json.return_value = {
        "data": {
            "customers": {
                "items": [{"id": "EXT-GQL-1", "code": "C-GQL-1", "name": "GraphQL Customer"}],
                "next_cursor": None,
            }
        }
    }
    with (
        patch("app.modules.integration_engine.adapters.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch("app.modules.integration_engine.adapters.httpx.Client", _mock_httpx_client(post_responses=[sync_page])),
    ):
        sync_resp = client.post(
            "/api/v1/sync/runs",
            headers=headers,
            json={
                "connection_id": conn_id,
                "external_resource": "customers",
                "resource_operation_name": "list_customers",
                "canonical_entity_type": "customer",
                "direction": "inbound",
                "sync_mode": "full",
            },
        )
    assert sync_resp.status_code == 201, sync_resp.text
    assert sync_resp.json()["status"] == "completed"
    assert sync_resp.json()["events_processed"] == 1

    # Verify canonical record & ExternalRecordLink
    cust_resp = client.get("/api/v1/canonical/customers", headers=headers)
    assert cust_resp.status_code == 200
    assert any(c["customer_code"] == "C-GQL-1" for c in cust_resp.json())

    links_resp = client.get("/api/v1/canonical/external-links", headers=headers)
    assert links_resp.status_code == 200
    assert any(l["external_record_id"] == "EXT-GQL-1" and l["canonical_entity_type"] == "customer" for l in links_resp.json())

    # Verify sync runs & checkpoints
    runs_resp = client.get("/api/v1/sync/runs", headers=headers)
    assert runs_resp.status_code == 200
    assert len(runs_resp.json()) >= 1


def test_soap_full_mapping_and_sync_pipeline(client: TestClient):
    tenant = register_tenant(client, org_name="SOAP Sync Org")
    headers = auth_headers(tenant["access_token"])

    manifest = _create_manifest(
        client,
        headers,
        "generic-soap",
        ["basic"],
        {"customers": {"read": True, "write": False}},
    )
    with patch("app.modules.integration_engine.service.validate_outbound_url", side_effect=lambda u, **kw: u):
        conn_resp = client.post(
            "/api/v1/connections",
            headers=headers,
            json={
                "connector_manifest_id": manifest["id"],
                "name": "SOAP Sync Conn",
                "base_url": "https://soap.example.com",
                "auth_method": "basic",
                "is_test_provider": False,
            },
        )
    assert conn_resp.status_code == 201, conn_resp.text
    conn_id = conn_resp.json()["id"]

    cred_resp = client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"username": "u", "password": "p"},
    )
    assert cred_resp.status_code in (200, 201)

    with patch("app.modules.integration_engine.service.validate_outbound_url", side_effect=lambda u, **kw: u):
        def_resp = client.post(f"/api/v1/connections/{conn_id}/definitions/from-adapter", headers=headers)
    assert def_resp.status_code in (200, 201)

    map_resp = client.post(
        "/api/v1/mappings",
        headers=headers,
        json={
            "connection_id": conn_id,
            "external_resource": "customers",
            "canonical_entity_type": "customer",
            "rules": [
                {"source_field": "code", "target_field": "customer_code", "required": True},
                {"source_field": "name", "target_field": "name", "required": True},
            ],
        },
    )
    assert map_resp.status_code == 201, map_resp.text
    mapping_id = map_resp.json()["id"]
    assert client.post(f"/api/v1/mappings/{mapping_id}/review", headers=headers, json={"decision": "approved"}).status_code == 200
    dry_run = client.post(
        f"/api/v1/mappings/{mapping_id}/test", headers=headers,
        json={"sample_payload": {"code": "C-1", "name": "Fixture Customer"}},
    )
    assert dry_run.status_code == 200 and dry_run.json()["valid"], dry_run.text
    assert client.post(f"/api/v1/mappings/{mapping_id}/activate", headers=headers).status_code == 200

    soap_ok_xml = """<?xml version="1.0"?>
    <soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
      <soapenv:Body>
        <ListCustomersResponse>
          <items><id>EXT-SOAP-1</id><code>C-SOAP-1</code><name>SOAP Customer</name></items>
        </ListCustomersResponse>
      </soapenv:Body>
    </soapenv:Envelope>"""
    ok_resp = MagicMock(status_code=200, text=soap_ok_xml, content=soap_ok_xml.encode(), headers={})

    with (
        patch("app.modules.integration_engine.adapters.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch("app.modules.integration_engine.adapters.httpx.Client", _mock_httpx_client(post_responses=[ok_resp])),
    ):
        sync_resp = client.post(
            "/api/v1/sync/runs",
            headers=headers,
            json={
                "connection_id": conn_id,
                "external_resource": "customers",
                "resource_operation_name": "list_customers",
                "canonical_entity_type": "customer",
                "direction": "inbound",
                "sync_mode": "full",
            },
        )
    assert sync_resp.status_code == 201, sync_resp.text
    assert sync_resp.json()["status"] == "completed"
    assert sync_resp.json()["events_processed"] == 1

    cust_resp = client.get("/api/v1/canonical/customers", headers=headers)
    assert cust_resp.status_code == 200
    assert any(c["customer_code"] == "C-SOAP-1" for c in cust_resp.json())
