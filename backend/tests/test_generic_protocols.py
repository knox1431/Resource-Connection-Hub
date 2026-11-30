"""Phase 1: Generic REST, GraphQL, and SOAP Protocol Integration Tests."""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.errors import RCHError
from app.modules.integration_engine.adapters import (
    _safe_parse_xml,
    get_provider_adapter,
    list_provider_adapters,
)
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


def test_generic_adapters_registered_with_metadata():
    keys = {a.adapter_key() for a in list_provider_adapters()}
    assert {"generic-rest", "generic-graphql", "generic-soap"}.issubset(keys)

    gql = get_provider_adapter("generic-graphql")
    assert gql is not None
    assert gql.provider_metadata().system_category.value == "generic_graphql"

    soap = get_provider_adapter("generic-soap")
    assert soap is not None
    assert soap.provider_metadata().system_category.value == "generic_soap"


def test_xxe_rejected_by_safe_xml_parser():
    with pytest.raises(RCHError) as exc_info:
        _safe_parse_xml('<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><root>&xxe;</root>')
    assert exc_info.value.code == "unsafe_xml_payload"


def test_graphql_discovery_execution_and_error_normalization(client: TestClient):
    tenant = register_tenant(client, org_name="GraphQL Org")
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
                "name": "GQL Connection",
                "base_url": "https://api.example.com",
                "auth_method": "bearer_token",
                "is_test_provider": False,
            },
        )
    assert conn_resp.status_code == 201, conn_resp.text
    conn_id = conn_resp.json()["id"]

    cred_resp = client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"bearer_token": "secret-gql-token"},
    )
    assert cred_resp.status_code in (200, 201), cred_resp.text

    with patch("app.modules.integration_engine.service.validate_outbound_url", side_effect=lambda u, **kw: u):
        def_resp = client.post(
            f"/api/v1/connections/{conn_id}/definitions/from-adapter",
            headers=headers,
        )
    assert def_resp.status_code in (200, 201), def_resp.text
    assert def_resp.json()["status"] == "active"

    introspection_resp = MagicMock()
    introspection_resp.status_code = 200
    introspection_resp.json.return_value = {
        "data": {
            "__schema": {
                "queryType": {
                    "name": "Query",
                    "fields": [
                        {"name": "customers", "type": {"kind": "OBJECT", "name": "CustomerPage"}},
                    ],
                },
                "types": [
                    {
                        "name": "CustomerPage",
                        "kind": "OBJECT",
                        "fields": [
                            {"name": "items", "type": {"kind": "LIST", "ofType": {"kind": "OBJECT", "name": "Customer"}}},
                            {"name": "next_cursor", "type": {"kind": "SCALAR", "name": "String"}},
                        ],
                    },
                    {
                        "name": "Customer",
                        "kind": "OBJECT",
                        "fields": [
                            {"name": "id", "type": {"kind": "SCALAR", "name": "ID"}},
                        ],
                    },
                ],
            }
        }
    }

    with (
        patch("app.modules.capability_discovery.service.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch(
            "app.modules.capability_discovery.service.httpx.Client",
            _mock_httpx_client(post_responses=[introspection_resp]),
        ),
    ):
        disc_resp = client.post(
            f"/api/v1/connections/{conn_id}/discover",
            headers=headers,
            json={},
        )
    assert disc_resp.status_code == 200, disc_resp.text
    disc_data = disc_resp.json()
    assert disc_data["metadata_supported"] is True
    assert disc_data["discovery_source"] == "api_metadata"
    assert disc_data["capabilities"][0]["resource_name"] == "customers"

    page1 = MagicMock(status_code=200, content=b"{}", headers={"content-type": "application/json"})
    page1.json.return_value = {"data": {"customers": {"items": [{"id": "c1"}], "next_cursor": "cur-2"}}}
    page2 = MagicMock(status_code=200, content=b"{}", headers={"content-type": "application/json"})
    page2.json.return_value = {"data": {"customers": {"items": [{"id": "c2"}], "next_cursor": None}}}

    with (
        patch("app.modules.integration_engine.adapters.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch(
            "app.modules.integration_engine.adapters.httpx.Client",
            _mock_httpx_client(post_responses=[page1, page2]),
        ),
    ):
        exec_resp = client.post(
            f"/api/v1/connections/{conn_id}/execute",
            headers=headers,
            json={"resource_name": "list_customers", "paginate": True},
        )
    assert exec_resp.status_code == 200, exec_resp.text
    exec_data = exec_resp.json()
    assert exec_data["pages_fetched"] == 2
    assert len(exec_data["items"]) == 2

    # GraphQL errors[] normalization
    err_resp = MagicMock(status_code=200, content=b"{}", headers={})
    err_resp.json.return_value = {"errors": [{"message": "Field 'bad' not found"}]}
    with (
        patch("app.modules.integration_engine.adapters.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch(
            "app.modules.integration_engine.adapters.httpx.Client",
            _mock_httpx_client(post_responses=[err_resp]),
        ),
    ):
        fail_resp = client.post(
            f"/api/v1/connections/{conn_id}/execute",
            headers=headers,
            json={"resource_name": "list_customers"},
        )
    assert fail_resp.status_code == 502
    assert fail_resp.json()["error"]["code"] == "upstream_graphql_error"


def test_soap_wsdl_discovery_execution_and_fault_normalization(client: TestClient):
    tenant = register_tenant(client, org_name="SOAP Org")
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
                "name": "SOAP Connection",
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
        json={"username": "soap_user", "password": "soap_password"},
    )
    assert cred_resp.status_code in (200, 201), cred_resp.text

    with patch("app.modules.integration_engine.service.validate_outbound_url", side_effect=lambda u, **kw: u):
        def_resp = client.post(
            f"/api/v1/connections/{conn_id}/definitions/from-adapter",
            headers=headers,
        )
    assert def_resp.status_code in (200, 201), def_resp.text
    assert def_resp.json()["status"] == "active"

    wsdl_xml = """<?xml version="1.0"?>
    <definitions xmlns="http://schemas.xmlsoap.org/wsdl/" xmlns:xsd="http://www.w3.org/2001/XMLSchema">
      <types>
        <xsd:schema>
          <xsd:complexType name="ListCustomersResponse">
            <xsd:sequence>
              <xsd:element name="customerId" type="xsd:string"/>
              <xsd:element name="name" type="xsd:string"/>
            </xsd:sequence>
          </xsd:complexType>
        </xsd:schema>
      </types>
      <portType name="CustomerPort">
        <operation name="ListCustomers"/>
      </portType>
    </definitions>"""
    wsdl_resp = MagicMock(status_code=200, text=wsdl_xml)

    with (
        patch("app.modules.capability_discovery.service.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch(
            "app.modules.capability_discovery.service.httpx.Client",
            _mock_httpx_client(get_responses=[wsdl_resp]),
        ),
    ):
        disc_resp = client.post(f"/api/v1/connections/{conn_id}/discover", headers=headers, json={})
    assert disc_resp.status_code == 200, disc_resp.text
    assert disc_resp.json()["metadata_supported"] is True
    assert disc_resp.json()["capabilities"][0]["resource_name"] == "ListCustomers"

    soap_ok_xml = """<?xml version="1.0"?>
    <soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
      <soapenv:Body>
        <ListCustomersResponse>
          <items><id>101</id><name>Acme Corp</name></items>
          <items><id>102</id><name>Beta LLC</name></items>
        </ListCustomersResponse>
      </soapenv:Body>
    </soapenv:Envelope>"""
    ok_resp = MagicMock(status_code=200, text=soap_ok_xml, content=soap_ok_xml.encode(), headers={"content-type": "text/xml"})

    with (
        patch("app.modules.integration_engine.adapters.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch(
            "app.modules.integration_engine.adapters.httpx.Client",
            _mock_httpx_client(post_responses=[ok_resp]),
        ),
    ):
        exec_resp = client.post(
            f"/api/v1/connections/{conn_id}/execute",
            headers=headers,
            json={"resource_name": "list_customers"},
        )
    assert exec_resp.status_code == 200, exec_resp.text
    assert len(exec_resp.json()["items"]) == 2

    soap_fault_xml = """<?xml version="1.0"?>
    <soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/">
      <soapenv:Body>
        <soapenv:Fault>
          <faultcode>soapenv:Client</faultcode>
          <faultstring>Invalid customer filter</faultstring>
        </soapenv:Fault>
      </soapenv:Body>
    </soapenv:Envelope>"""
    fault_resp = MagicMock(status_code=500, text=soap_fault_xml, content=soap_fault_xml.encode(), headers={})

    with (
        patch("app.modules.integration_engine.adapters.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch(
            "app.modules.integration_engine.adapters.httpx.Client",
            _mock_httpx_client(post_responses=[fault_resp]),
        ),
    ):
        fail_resp = client.post(
            f"/api/v1/connections/{conn_id}/execute",
            headers=headers,
            json={"resource_name": "list_customers"},
        )
    assert fail_resp.status_code == 502
    assert fail_resp.json()["error"]["code"] == "upstream_soap_fault"
