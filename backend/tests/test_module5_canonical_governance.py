from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import auth_headers, register_tenant
from tests.test_module3_auth_manager import _create_conn_and_active_def


def test_canonical_extensibility_external_links_and_governance(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Canonical Conn"
    )

    # 1. Configure governance policy excluding sensitive 'email' and 'ssn' fields & disallowing AI
    pol = client.put(
        "/api/v1/governance/policies",
        headers=headers,
        json={
            "entity_type": "customer",
            "field_sync_policies": {"name": "read_write", "email": "excluded"},
            "sensitive_field_exclusions": ["email", "ssn"],
            "retention_days": 180,
            "audit_retention_days": 365,
            "ai_processing_authorized": False,
        },
    )
    assert pol.status_code == 200, pol.text
    assert pol.json()["ai_processing_authorized"] is False

    # 2. Create canonical customer with provider extensions, unknown fields, and external link
    c_resp = client.post(
        "/api/v1/canonical/customers",
        headers=headers,
        json={
            "customer_code": "C-001",
            "name": "Acme Logistics",
            "email": "private@acme.example",
            "extensions": {"provider_tier": "gold", "ssn": "should-be-stripped"},
            "unmapped_provider_flag": "preserved_in_unknown_fields",
            "external_connection_id": conn_id,
            "external_resource": "customers",
            "external_record_id": "CUST-001",
        },
    )
    assert c_resp.status_code == 201, c_resp.text
    cust = c_resp.json()
    assert cust["schema_version"] == "1.0.0"
    assert "email" not in cust  # excluded by governance policy!
    assert "ssn" not in cust["extensions"]
    assert cust["extensions"]["provider_tier"] == "gold"
    assert cust["unknown_fields"]["unmapped_provider_flag"] == "preserved_in_unknown_fields"

    # External record link persisted
    links = client.get("/api/v1/canonical/external-links", headers=headers).json()
    assert len(links) == 1
    assert links[0]["external_record_id"] == "CUST-001"
    assert links[0]["canonical_entity_id"] == cust["id"]

    # 3. Governed export strips sensitive fields and creates audit + access log
    exp = client.post(
        "/api/v1/governance/export",
        headers=headers,
        json={"entity_type": "customer", "purpose": "quarterly compliance review"},
    )
    assert exp.status_code == 200
    assert exp.json()["record_count"] == 1
    assert "email" not in exp.json()["records"][0]

    # 4. Tenant isolation: another tenant cannot see customer or links
    other = register_tenant(client, org_name="Isolated Corp")
    other_headers = auth_headers(other["access_token"], other["active_organization"]["id"])
    assert client.get("/api/v1/canonical/customers", headers=other_headers).json() == []
    assert client.get("/api/v1/canonical/external-links", headers=other_headers).json() == []

    # 5. Governed deletion removes entity and external record link
    deleted = client.post(
        "/api/v1/governance/delete-entity",
        headers=headers,
        json={
            "entity_type": "customer",
            "entity_id": cust["id"],
            "reason": "customer erasure request",
        },
    )
    assert deleted.status_code == 200
    assert client.get("/api/v1/canonical/customers", headers=headers).json() == []
    assert client.get("/api/v1/canonical/external-links", headers=headers).json() == []
