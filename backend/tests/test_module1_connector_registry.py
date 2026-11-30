from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import auth_headers, register_tenant


def _sample_test_provider_manifest(version: str = "1.0.0") -> dict:
    return {
        "connector_key": "generic-local-test-provider",
        "provider_name": "RCH Local Test Harness (Non-Production)",
        "product_name": "Generic Local Test Provider",
        "product_version": "1.0",
        "connector_version": version,
        "is_test_provider": True,
        "description": "Local test provider strictly for validating RCH connector framework.",
        "auth_methods": [
            "oauth2_auth_code_pkce",
            "oauth2_client_credentials",
            "api_key",
            "bearer_token",
            "basic",
        ],
        "supported_resources": [
            {
                "name": "customers",
                "operations": ["read", "list", "create"],
                "supports_read": True,
                "supports_write": True,
                "supports_delete": False,
                "supports_compensation": False,
            },
            {
                "name": "inventory",
                "operations": ["read", "list"],
                "supports_read": True,
                "supports_write": False,
                "supports_delete": False,
                "supports_compensation": False,
                "notes": "Read-only stock balances; reservations use reservations resource.",
            },
            {
                "name": "reservations",
                "operations": ["read", "list", "create", "delete", "compensate"],
                "supports_read": True,
                "supports_write": True,
                "supports_delete": True,
                "supports_compensation": True,
            },
        ],
        "supported_operations": ["read", "list", "create", "delete", "compensate"],
        "pagination_capabilities": {
            "strategies": ["cursor", "offset"],
            "max_page_size": 200,
            "default_page_size": 50,
        },
        "webhook_capabilities": {
            "supported": True,
            "signature_verification": True,
            "signature_header": "X-Test-Provider-Signature",
            "event_types": ["order.created", "inventory.updated"],
        },
        "polling_capabilities": {
            "supported": True,
            "min_interval_seconds": 10,
            "supports_incremental_cursor": True,
        },
        "rate_limit_behavior": {
            "requests_per_minute": 120,
            "burst_limit": 20,
            "respects_retry_after": True,
            "rate_limit_headers": ["Retry-After"],
        },
        "known_restrictions": [
            "Non-production local test provider only",
            "Inventory resource is read-only; mutations require reservations endpoint",
        ],
    }


def test_connector_registration_and_versioning(client: TestClient) -> None:
    tenant = register_tenant(client, org_name="Registry Org", org_slug="registry-org")
    headers = auth_headers(tenant["access_token"], tenant["active_organization"]["id"])

    # Register v1.0.0
    create_v1 = client.post("/api/v1/connectors", headers=headers, json=_sample_test_provider_manifest("1.0.0"))
    assert create_v1.status_code == 201, create_v1.text
    v1 = create_v1.json()
    assert v1["connector_key"] == "generic-local-test-provider"
    assert v1["connector_version"] == "1.0.0"
    assert v1["is_test_provider"] is True
    assert v1["read_write_capabilities"]["inventory"]["write"] is False
    assert v1["read_write_capabilities"]["reservations"]["compensate"] is True
    assert len(v1["manifest_checksum"]) == 64

    # Duplicate version MUST fail (409 Conflict)
    dup = client.post("/api/v1/connectors", headers=headers, json=_sample_test_provider_manifest("1.0.0"))
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "connector_manifest_version_exists"

    # New version v1.1.0 succeeds
    create_v2 = client.post("/api/v1/connectors", headers=headers, json=_sample_test_provider_manifest("1.1.0"))
    assert create_v2.status_code == 201

    # Deprecate v1.0.0
    dep = client.patch(
        f"/api/v1/connectors/{v1['id']}/status",
        headers=headers,
        json={"status": "deprecated"},
    )
    assert dep.status_code == 200
    assert dep.json()["status"] == "deprecated"

    # List active only
    active_list = client.get("/api/v1/connectors?status=active", headers=headers)
    assert active_list.status_code == 200
    assert [m["connector_version"] for m in active_list.json()] == ["1.1.0"]

    # Audit trail persisted for registration & deprecation
    audits = client.get(
        "/api/v1/audit-events?operation=connector_registry.register", headers=headers
    )
    assert audits.status_code == 200
    assert audits.json()["total"] == 2


def test_capability_validation_rejects_inconsistent_manifests(client: TestClient) -> None:
    tenant = register_tenant(client, org_name="Validation Org", org_slug="validation-org")
    headers = auth_headers(tenant["access_token"], tenant["active_organization"]["id"])

    # 1. Resource declares 'create' while supports_write=False
    bad_rw = _sample_test_provider_manifest("1.0.0")
    bad_rw["supported_resources"][0]["supports_write"] = False
    r1 = client.post("/api/v1/connectors", headers=headers, json=bad_rw)
    assert r1.status_code == 422

    # 2. Resource declares operation not present in manifest supported_operations
    bad_op = _sample_test_provider_manifest("1.0.1")
    bad_op["supported_operations"] = ["read", "list"]
    r2 = client.post("/api/v1/connectors", headers=headers, json=bad_op)
    assert r2.status_code == 422

    # 3. Webhook signature verification without signature_header
    bad_wh = _sample_test_provider_manifest("1.0.2")
    bad_wh["webhook_capabilities"]["signature_header"] = None
    r3 = client.post("/api/v1/connectors", headers=headers, json=bad_wh)
    assert r3.status_code == 422

    # 4. Neither webhook nor polling supported
    bad_sync = _sample_test_provider_manifest("1.0.3")
    bad_sync["webhook_capabilities"]["supported"] = False
    bad_sync["webhook_capabilities"]["signature_verification"] = False
    bad_sync["polling_capabilities"]["supported"] = False
    r4 = client.post("/api/v1/connectors", headers=headers, json=bad_sync)
    assert r4.status_code == 422


def test_connector_registry_tenant_isolation_and_rbac(client: TestClient) -> None:
    t1 = register_tenant(client, org_name="Tenant One", org_slug="tenant-one")
    t2 = register_tenant(client, org_name="Tenant Two", org_slug="tenant-two")
    h1 = auth_headers(t1["access_token"], t1["active_organization"]["id"])
    h2 = auth_headers(t2["access_token"], t2["active_organization"]["id"])

    created = client.post("/api/v1/connectors", headers=h1, json=_sample_test_provider_manifest("1.0.0"))
    assert created.status_code == 201
    manifest_id = created.json()["id"]

    # Tenant 2 cannot view or list Tenant 1's connector manifest
    assert client.get("/api/v1/connectors", headers=h2).json() == []
    assert client.get(f"/api/v1/connectors/{manifest_id}", headers=h2).status_code == 404

    # Operator/viewer cannot register manifests (admin/owner only)
    add_op = client.post(
        "/api/v1/memberships",
        headers=h1,
        json={
            "email": "op-t1@example.com",
            "full_name": "Operator One",
            "password": "OperatorPassword1!",
            "role": "operator",
        },
    )
    assert add_op.status_code == 201
    op_login = client.post(
        "/api/v1/auth/login",
        json={"email": "op-t1@example.com", "password": "OperatorPassword1!"},
    )
    op_headers = auth_headers(op_login.json()["access_token"], t1["active_organization"]["id"])
    # Operator can read
    assert len(client.get("/api/v1/connectors", headers=op_headers).json()) == 1
    # Operator cannot register
    assert (
        client.post(
            "/api/v1/connectors", headers=op_headers, json=_sample_test_provider_manifest("2.0.0")
        ).status_code
        == 403
    )
