"""Tests for Stage 1 & 2 Formal Provider Adapter Foundation and Readiness Contracts.

Covers Section 6 requirements:
1. Adapter registration & provider identification
2. Configuration validation (HubSpot, Odoo, ERPNext, Generic REST, Test Provider)
3. Unsupported operation handling
4. Error normalization (using mocked provider responses; never claiming live external connectivity)
5. Authentication validation & failure handling
6. Tenant isolation & RBAC enforcement
7. Secret redaction (including safe .env.local variable presence inspection)
8. Generic REST compatibility
9. Existing local test-provider compatibility
"""
from __future__ import annotations

import pathlib
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.errors import RCHError
from app.modules.integration_engine.adapters import (
    AdapterImplementationStage,
    ProviderAdapter,
    ProviderAdapterMetadata,
    ProviderResourceSpec,
    SystemCategory,
    evaluate_provider_readiness,
    get_provider_adapter,
    inspect_env_variable_presence,
    list_provider_adapters,
    register_provider_adapter,
    resolve_adapter_for_connector_key,
)
from app.modules.integration_engine.http_client import execute_outbound_operation
from tests.conftest import auth_headers, register_tenant


def test_adapter_registration_and_provider_identification(client: TestClient) -> None:
    adapters = {a.adapter_key(): a for a in list_provider_adapters()}
    assert "generic-rest" in adapters
    assert "generic-local-test-provider" in adapters
    assert "hubspot-crm" in adapters
    assert "odoo-ims" in adapters
    assert "erpnext-vms" in adapters

    # Verify provider categories & stages
    hs_meta = adapters["hubspot-crm"].provider_metadata()
    assert hs_meta.system_category == SystemCategory.CRM
    assert hs_meta.implementation_stage == AdapterImplementationStage.IMPLEMENTED
    assert hs_meta.is_test_provider is False

    odoo_meta = adapters["odoo-ims"].provider_metadata()
    assert odoo_meta.system_category == SystemCategory.IMS
    assert odoo_meta.implementation_stage == AdapterImplementationStage.IMPLEMENTED
    assert odoo_meta.is_test_provider is False

    erp_meta = adapters["erpnext-vms"].provider_metadata()
    assert erp_meta.system_category == SystemCategory.VMS
    assert erp_meta.implementation_stage == AdapterImplementationStage.IMPLEMENTED
    assert erp_meta.is_test_provider is False

    test_meta = adapters["generic-local-test-provider"].provider_metadata()
    assert test_meta.system_category == SystemCategory.TEST_HARNESS
    assert test_meta.implementation_stage == AdapterImplementationStage.IMPLEMENTED
    assert test_meta.is_test_provider is True

    # Custom adapter registration works dynamically without engine changes
    class CustomWarehouseAdapter(ProviderAdapter):
        def provider_metadata(self) -> ProviderAdapterMetadata:
            return ProviderAdapterMetadata(
                adapter_key="custom-wms-test",
                provider_name="Custom WMS",
                product_name="Custom WMS v1",
                system_category=SystemCategory.IMS,
                supported_versions=["1.0"],
                adapter_version="1.0.0",
                is_test_provider=False,
                implementation_stage=AdapterImplementationStage.READINESS_DEFINED_STAGE3,
                description="Custom WMS adapter for registration test.",
                supported_auth_methods=["bearer_token"],
                required_config_fields=[],
                optional_config_fields=[],
                required_credential_fields_by_auth={"bearer_token": ["bearer_token"]},
                required_scopes_or_permissions=[],
                resources=[
                    ProviderResourceSpec(
                        name="stock",
                        canonical_entity_type="inventory_balance",
                        endpoint_path="/api/stock",
                        read_operations=["read", "list"],
                        write_operations=[],
                    )
                ],
                pagination_strategies=["cursor"],
                default_pagination_rules={"strategy": "cursor", "items_path": "items"},
                supports_webhooks=False,
                webhook_signature_header=None,
                supports_polling=True,
                supports_token_refresh=False,
                supports_remote_revocation=False,
                health_probe_path="/api/health",
                known_restrictions=[],
            )

    register_provider_adapter(CustomWarehouseAdapter())
    assert get_provider_adapter("custom-wms-test") is not None

    # Verify HTTP API listing
    tenant = register_tenant(client, org_name="Adapter Catalog Org")
    headers = auth_headers(tenant["access_token"], tenant["active_organization"]["id"])
    resp = client.get("/api/v1/integrations/adapters", headers=headers)
    assert resp.status_code == 200
    keys = {item["adapter_key"] for item in resp.json()}
    assert {"generic-rest", "generic-local-test-provider", "hubspot-crm", "odoo-ims", "erpnext-vms"}.issubset(
        keys
    )


def test_configuration_validation_for_hubspot_odoo_and_erpnext(client: TestClient) -> None:
    tenant = register_tenant(client, org_name="Config Validation Org")
    headers = auth_headers(tenant["access_token"], tenant["active_organization"]["id"])

    # 1. Odoo IMS requires 'database' and valid 'hosting_type'
    odoo_missing = client.post(
        "/api/v1/integrations/adapters/odoo-ims/validate-config",
        headers=headers,
        json={
            "base_url": "https://odoo.acme.example.com",
            "auth_method": "api_key",
            "extra_config": {},
        },
    )
    assert odoo_missing.status_code == 200
    body_missing = odoo_missing.json()
    assert body_missing["configuration_valid"] is False
    assert any("database" in err for err in body_missing["configuration_errors"])
    assert any("hosting_type" in err for err in body_missing["configuration_errors"])

    # Odoo Online Standard plan must be rejected
    odoo_std = client.post(
        "/api/v1/integrations/adapters/odoo-ims/validate-config",
        headers=headers,
        json={
            "base_url": "https://odoo.acme.example.com",
            "auth_method": "api_key",
            "extra_config": {"database": "acme_prod", "hosting_type": "odoo_online_standard"},
        },
    )
    assert odoo_std.json()["configuration_valid"] is False

    # Valid Odoo config + valid credentials structure passes
    odoo_valid = client.post(
        "/api/v1/integrations/adapters/odoo-ims/validate-config",
        headers=headers,
        json={
            "base_url": "https://odoo.acme.example.com",
            "auth_method": "api_key",
            "extra_config": {"database": "acme_prod", "hosting_type": "odoo_sh"},
            "credential_payload": {"username": "ops@acme.example.com", "api_key": "super-secret-odoo-key"},
        },
    )
    assert odoo_valid.status_code == 200
    assert odoo_valid.json()["overall_valid"] is True
    # Secret must NEVER appear in response
    assert "super-secret-odoo-key" not in odoo_valid.text

    # 2. HubSpot rejects deprecated query-param API keys
    hs_bad_cred = client.post(
        "/api/v1/integrations/adapters/hubspot-crm/validate-config",
        headers=headers,
        json={
            "base_url": "https://api.hubapi.com",
            "auth_method": "api_key",
            "credential_payload": {"api_key": "pat-na1-secret-token", "api_key_in": "query"},
        },
    )
    assert hs_bad_cred.status_code == 200
    assert hs_bad_cred.json()["credentials_valid"] is False
    assert "pat-na1-secret-token" not in hs_bad_cred.text

    # 3. ERPNext requires BOTH api_key and api_secret
    erp_missing_secret = client.post(
        "/api/v1/integrations/adapters/erpnext-vms/validate-config",
        headers=headers,
        json={
            "base_url": "https://erp.acme.example.com",
            "auth_method": "api_key",
            "credential_payload": {"api_key": "erp-key-only"},
        },
    )
    assert erp_missing_secret.json()["credentials_valid"] is False
    assert any("API Secret" in e for e in erp_missing_secret.json()["credential_errors"])

    erp_valid = client.post(
        "/api/v1/integrations/adapters/erpnext-vms/validate-config",
        headers=headers,
        json={
            "base_url": "https://erp.acme.example.com",
            "auth_method": "api_key",
            "credential_payload": {"api_key": "erp-key-123", "api_secret": "erp-secret-456"},
        },
    )
    assert erp_valid.json()["overall_valid"] is True
    assert "erp-secret-456" not in erp_valid.text


def test_unsupported_operation_handling() -> None:
    hs = get_provider_adapter("hubspot-crm")
    assert hs is not None
    # Reading deals is supported; Stage 3A HubSpot CRM adapter is read-only (no write mutations)
    hs.assert_operation_supported("deals", "read")
    hs.assert_operation_supported("deals", "list")
    with pytest.raises(RCHError) as exc_deal_write:
        hs.assert_operation_supported("deals", "update")
    assert exc_deal_write.value.error_category == "unsupported_capability"
    assert exc_deal_write.value.code == "adapter_operation_not_supported"
    # Writing line_items or deleting products is unsupported in the Stage 3A read-only contract
    with pytest.raises(RCHError) as exc_info:
        hs.assert_operation_supported("line_items", "create")
    assert exc_info.value.error_category == "unsupported_capability"
    assert exc_info.value.code == "adapter_operation_not_supported"

    # Unknown resource on typed adapter is rejected
    with pytest.raises(RCHError) as exc_res:
        hs.assert_operation_supported("nonexistent_object", "read")
    assert exc_res.value.code == "adapter_resource_not_supported"

    # Odoo inventory (stock.quant) and goods_receipts are read-only in Stage 3C
    odoo = get_provider_adapter("odoo-ims")
    assert odoo is not None
    odoo.assert_operation_supported("inventory", "list")
    odoo.assert_operation_supported("goods_receipts", "read")
    with pytest.raises(RCHError) as exc_odoo:
        odoo.assert_operation_supported("inventory", "update")
    assert exc_odoo.value.error_category == "unsupported_capability"

    # ERPNext products and purchase_orders are read-only in Stage 3B
    erp = get_provider_adapter("erpnext-vms")
    assert erp is not None
    erp.assert_operation_supported("purchase_orders", "read")
    erp.assert_operation_supported("purchase_orders", "list")
    with pytest.raises(RCHError) as exc_erp_write:
        erp.assert_operation_supported("purchase_orders", "create")
    assert exc_erp_write.value.error_category == "unsupported_capability"
    with pytest.raises(RCHError) as exc_erp:
        erp.assert_operation_supported("products", "delete")
    assert exc_erp.value.error_category == "unsupported_capability"


def test_error_normalization_and_mocked_upstream_responses() -> None:
    hs = get_provider_adapter("hubspot-crm")
    odoo = get_provider_adapter("odoo-ims")
    erp = get_provider_adapter("erpnext-vms")
    assert hs and odoo and erp

    # 1. HubSpot MISSING_SCOPES (403)
    hs_err = hs.normalize_error(
        status_code=403,
        body_text='{"status":"error","message":"This app has not been granted all required scopes.","category":"MISSING_SCOPES"}',
        headers={},
    )
    assert hs_err.error_category == "authorization_error"
    assert hs_err.code == "hubspot_missing_scopes"

    # 2. HubSpot RATE_LIMITS (429) with Retry-After
    hs_rl = hs.normalize_error(
        status_code=429,
        body_text='{"status":"error","message":"You have reached your secondly limit.","category":"RATE_LIMITS"}',
        headers={"Retry-After": "4"},
    )
    assert hs_rl.status_code == 429
    assert hs_rl.error_category == "rate_limited"
    assert hs_rl.details["retry_after"] == "4"

    # 3. Odoo AccessDenied -> authentication_error
    odoo_auth_err = odoo.normalize_error(
        status_code=401,
        body_text='{"jsonrpc":"2.0","error":{"code":200,"message":"Odoo Server Error","data":{"name":"odoo.exceptions.AccessDenied","message":"Access Denied"}}}',
        headers={},
    )
    assert odoo_auth_err.error_category == "authentication_error"
    assert odoo_auth_err.code == "odoo_access_denied"

    # 4. ERPNext DuplicateEntryError -> conflict_error
    erp_dup = erp.normalize_error(
        status_code=409,
        body_text='{"exc_type":"DuplicateEntryError","_error_message":"Supplier SUP-001 already exists"}',
        headers={},
    )
    assert erp_dup.error_category == "conflict_error"
    assert erp_dup.code == "erpnext_duplicateentryerror"

    # 5. Mocked outbound transport call normalizes ERPNext PermissionError & redacts secrets
    class _FakeStreamResp:
        status_code = 403
        headers = {"Content-Type": "application/json"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_bytes(self):
            yield b'{"exc_type":"PermissionError","message":"No permission for Purchase Order with token Bearer secret_leak_999"}'

    with (
        patch("app.modules.integration_engine.http_client.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch("httpx.Client.stream", return_value=_FakeStreamResp()),
    ):
        with pytest.raises(RCHError) as exc_transport:
            execute_outbound_operation(
                connection_id="conn-mock-1",
                base_url="https://erp.acme.example.com",
                resource={"name": "list_pos", "method": "GET", "path": "/api/resource/Purchase%20Order"},
                default_headers={},
                default_query_params={},
                auth_headers={"Authorization": "token key:secret"},
                auth_query_params=None,
                path_params={},
                query_params={},
                extra_headers={},
                json_body=None,
                pagination_rules={"strategy": "none"},
                timeout_settings={},
                rate_limit_settings={"requests_per_minute": 100},
                error_mappings={},
                max_response_bytes=1024 * 1024,
                allow_test_provider_host=False,
                adapter=erp,
            )
        assert exc_transport.value.error_category == "authorization_error"
        assert exc_transport.value.code == "erpnext_permissionerror"
        assert "secret_leak_999" not in exc_transport.value.message
        assert "secret_leak_999" not in str(exc_transport.value.details)


def test_authentication_formatting_and_credential_validation(client: TestClient) -> None:
    hs = get_provider_adapter("hubspot-crm")
    erp = get_provider_adapter("erpnext-vms")
    assert hs and erp

    # HubSpot formats api_key / bearer_token as Authorization: Bearer <token>
    hs_hdrs, hs_qp = hs.build_auth_headers_and_query(
        auth_method="api_key",
        secrets_dict={"api_key": "pat-na1-example"},
        metadata_safe={},
    )
    assert hs_hdrs == {"Authorization": "Bearer pat-na1-example"}
    assert hs_qp == {}

    # ERPNext formats api_key + api_secret as Authorization: token <key>:<secret>
    erp_hdrs, erp_qp = erp.build_auth_headers_and_query(
        auth_method="api_key",
        secrets_dict={"api_key": "k123", "api_secret": "s456"},
        metadata_safe={},
    )
    assert erp_hdrs == {"Authorization": "token k123:s456"}
    assert erp_qp == {}

    # Missing ERPNext secret raises authentication_error
    with pytest.raises(RCHError) as exc_erp:
        erp.build_auth_headers_and_query(
            auth_method="api_key",
            secrets_dict={"api_key": "k123"},
            metadata_safe={},
        )
    assert exc_erp.value.error_category == "authentication_error"


def test_tenant_isolation_and_secret_redaction_on_adapter_endpoints(
    client: TestClient, tmp_path: pathlib.Path
) -> None:
    t1 = register_tenant(client, org_name="Adapter Tenant 1")
    t2 = register_tenant(client, org_name="Adapter Tenant 2")
    h1 = auth_headers(t1["access_token"], t1["active_organization"]["id"])
    h2 = auth_headers(t2["access_token"], t2["active_organization"]["id"])

    # Unauthenticated calls must fail with 401
    assert client.get("/api/v1/integrations/adapters").status_code == 401
    assert client.get("/api/v1/integrations/adapters/hubspot-crm/readiness").status_code == 401

    # Register ERPNext manifest in Tenant 1
    erp_adapter = get_provider_adapter("erpnext-vms")
    assert erp_adapter is not None
    m1 = client.post("/api/v1/connectors", headers=h1, json=erp_adapter.build_manifest_template())
    assert m1.status_code == 201, m1.text

    # Create connection in Tenant 1 (using public domain with DNS resolution mocked)
    with patch("app.modules.integration_engine.service.validate_outbound_url", side_effect=lambda u, **kw: u):
        c1 = client.post(
            "/api/v1/connections",
            headers=h1,
            json={
                "connector_manifest_id": m1.json()["id"],
                "name": "Tenant 1 ERPNext",
                "auth_method": "api_key",
                "base_url": "https://erp.tenant1.example.com",
            },
        )
    assert c1.status_code == 201, c1.text
    conn_id = c1.json()["id"]

    # Storing ERPNext credential without api_secret fails validation via adapter contract
    bad_cred = client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=h1,
        json={"api_key": "t1-erp-key"},
    )
    assert bad_cred.status_code == 400
    assert bad_cred.json()["error"]["code"] == "adapter_credentials_invalid"

    # Storing valid ERPNext key + secret succeeds and redacts both
    good_cred = client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=h1,
        json={"api_key": "t1-erp-key-real", "api_secret": "t1-erp-secret-never-expose"},
    )
    assert good_cred.status_code == 201, good_cred.text
    assert "t1-erp-key-real" not in good_cred.text
    assert "t1-erp-secret-never-expose" not in good_cred.text

    # Tenant 2 cannot see Tenant 1's connection or credentials
    assert client.get(f"/api/v1/connections/{conn_id}", headers=h2).status_code == 404
    assert client.get(f"/api/v1/connections/{conn_id}/credentials", headers=h2).status_code == 404

    # Safe .env.local presence check NEVER returns secret values
    fake_env = tmp_path / ".env.local"
    fake_env.write_text(
        "HUBSPOT_API_KEY=pat-never-print-this-value-111\n"
        "ODOO_API_KEY=odoo-never-print-this-value-222\n"
        "ERPNEXT_API_KEY=erp-never-print-333\n"
        "ERPNEXT_SECRET_KEY=erp-secret-never-print-444\n",
        encoding="utf-8",
    )
    presence = inspect_env_variable_presence(
        ["HUBSPOT_API_KEY", "ODOO_API_KEY", "ODOO_URL", "ERPNEXT_API_KEY", "ERPNEXT_SECRET_KEY"],
        env_local_path=fake_env,
    )
    serialized = str(presence)
    assert "pat-never-print-this-value-111" not in serialized
    assert "odoo-never-print-this-value-222" not in serialized
    assert "erp-never-print-333" not in serialized
    assert "erp-secret-never-print-444" not in serialized
    assert presence["HUBSPOT_API_KEY"]["present_in_env_local_file"] is True
    assert presence["ODOO_URL"]["present_anywhere"] is False

    odoo_readiness = evaluate_provider_readiness("odoo-ims", env_local_path=fake_env)
    assert "ODOO_URL" in odoo_readiness["missing_env_variables"]
    assert "ODOO_DB" in odoo_readiness["missing_env_variables"]
    assert odoo_readiness["ready_for_live_connectivity"] is False
    assert "odoo-never-print-this-value-222" not in str(odoo_readiness)


def test_generic_rest_and_local_test_provider_backward_compatibility(
    client: TestClient, test_provider_url: str
) -> None:
    # Unknown custom connector_key resolves to GenericRestProviderAdapter
    fallback = resolve_adapter_for_connector_key("custom-enterprise-system-v1")
    assert fallback.adapter_key() == "generic-rest"
    fallback.assert_operation_supported("any_custom_resource", "any_custom_op")

    # Local test provider resolves to LocalTestProviderAdapter and executes live
    local_adapter = resolve_adapter_for_connector_key("generic-local-test-provider")
    assert local_adapter.adapter_key() == "generic-local-test-provider"
    assert local_adapter.provider_metadata().is_test_provider is True

    tenant = register_tenant(client, org_name="Compat Org")
    headers = auth_headers(tenant["access_token"], tenant["active_organization"]["id"])
    m_resp = client.post(
        "/api/v1/connectors",
        headers=headers,
        json=local_adapter.build_manifest_template(),
    )
    assert m_resp.status_code == 201, m_resp.text
    c_resp = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": m_resp.json()["id"],
            "name": "Compat Local Test Provider",
            "auth_method": "api_key",
            "base_url": test_provider_url,
        },
    )
    assert c_resp.status_code == 201, c_resp.text
    conn_id = c_resp.json()["id"]

    cred_resp = client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"api_key": "test-api-key-valid"},
    )
    assert cred_resp.status_code == 201

    hc = client.post(f"/api/v1/connections/{conn_id}/health-check", headers=headers)
    assert hc.status_code == 200
    assert hc.json()["healthy"] is True
