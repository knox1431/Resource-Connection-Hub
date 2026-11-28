from __future__ import annotations

from fastapi.testclient import TestClient

from tests.test_module3_auth_manager import _create_conn_and_active_def


def test_field_mapping_transforms_defaults_dry_run_and_validation(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Mapping Conn"
    )

    # 1. Invalid mapping missing required canonical field 'name' cannot be activated
    invalid_m = client.post(
        "/api/v1/mappings",
        headers=headers,
        json={
            "connection_id": conn_id,
            "external_resource": "customers",
            "canonical_entity_type": "customer",
            "origin": "manual",
            "rules": [{"source_field": "contact_email", "target_field": "email"}],
        },
    )
    assert invalid_m.status_code == 201
    assert invalid_m.json()["is_valid"] is False
    assert any("name" in e for e in invalid_m.json()["validation_errors"])

    act_fail = client.post(f"/api/v1/mappings/{invalid_m.json()['id']}/activate", headers=headers)
    assert act_fail.status_code == 400

    # 2. Valid manual customer mapping with transforms, defaults, and provider extensions
    valid_m = client.post(
        "/api/v1/mappings",
        headers=headers,
        json={
            "connection_id": conn_id,
            "external_resource": "customers",
            "canonical_entity_type": "customer",
            "origin": "manual",
            "rules": [
                {"source_field": "ext_id", "target_field": "customer_code", "transform": "trim"},
                {"source_field": "company_name", "target_field": "name", "transform": "trim"},
                {"source_field": "contact_email", "target_field": "email", "transform": "lower"},
                {"source_field": "currency_code", "target_field": "currency", "default_value": "USD", "transform": "upper"},
                {"source_field": "vip_flag", "target_field": "extensions.vip", "transform": "to_bool"},
            ],
        },
    )
    assert valid_m.status_code == 201, valid_m.text
    m_id = valid_m.json()["id"]
    assert valid_m.json()["is_valid"] is True
    assert valid_m.json()["version"] == 2

    # Dry-run test execution validates types, transforms, defaults, and unknown fields
    dry = client.post(
        f"/api/v1/mappings/{m_id}/test",
        headers=headers,
        json={
            "sample_payload": {
                "ext_id": " CUST-9 ",
                "company_name": "  Global Parts  ",
                "contact_email": "BUYER@GLOBAL.EXAMPLE",
                "vip_flag": "true",
                "extra_unmapped": 42,
            }
        },
    )
    assert dry.status_code == 200
    d_body = dry.json()
    assert d_body["valid"] is True
    assert d_body["canonical_output"]["customer_code"] == "CUST-9"
    assert d_body["canonical_output"]["name"] == "Global Parts"
    assert d_body["canonical_output"]["email"] == "buyer@global.example"
    assert d_body["canonical_output"]["currency"] == "USD"
    assert d_body["canonical_output"]["extensions"]["vip"] is True
    assert d_body["unknown_fields"] == {"extra_unmapped": 42}

    # Type error caught in dry-run (invalid email)
    bad_dry = client.post(
        f"/api/v1/mappings/{m_id}/test",
        headers=headers,
        json={"sample_payload": {"company_name": "X", "contact_email": "not-an-email"}},
    )
    assert bad_dry.json()["valid"] is False
    assert any("Type mismatch on 'email'" in e for e in bad_dry.json()["errors"])

    # Activate & deactivate + verify history
    assert client.post(f"/api/v1/mappings/{m_id}/activate", headers=headers).json()["status"] == "active"
    assert client.post(f"/api/v1/mappings/{m_id}/deactivate", headers=headers).json()["status"] == "inactive"
    hist = client.get(f"/api/v1/mappings/{m_id}/history", headers=headers).json()
    assert [h["action"] for h in hist] == ["deactivated", "activated", "created"]


def test_assisted_high_impact_mapping_requires_review_before_activation(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Assisted Map Conn"
    )
    client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"api_key": "test-api-key-valid"},
    )
    # Run live discovery so assisted suggestions pull discovered fields
    assert client.post(f"/api/v1/connections/{conn_id}/discover", headers=headers).status_code == 200

    suggest = client.post(
        "/api/v1/mappings/suggest",
        headers=headers,
        json={
            "connection_id": conn_id,
            "external_resource": "inventory",
            "canonical_entity_type": "inventory_balance",
        },
    )
    assert suggest.status_code == 200, suggest.text
    s_body = suggest.json()
    assert s_body["is_high_impact"] is True
    assert s_body["requires_review_before_activation"] is True
    assert len(s_body["suggested_rules"]) >= 4

    created = client.post(
        "/api/v1/mappings",
        headers=headers,
        json={
            "connection_id": conn_id,
            "external_resource": "inventory",
            "canonical_entity_type": "inventory_balance",
            "origin": "assisted_suggestion",
            "rules": s_body["suggested_rules"],
        },
    )
    assert created.status_code == 201
    m_id = created.json()["id"]
    assert created.json()["requires_review"] is True

    # Activation WITHOUT human review MUST be blocked!
    blocked = client.post(f"/api/v1/mappings/{m_id}/activate", headers=headers)
    assert blocked.status_code == 400
    assert blocked.json()["error"]["code"] == "mapping_review_required"

    # Explicit review allows activation
    rev = client.post(
        f"/api/v1/mappings/{m_id}/review",
        headers=headers,
        json={"notes": "Verified stock balance mapping accuracy"},
    )
    assert rev.status_code == 200
    assert rev.json()["reviewed_by_user_id"] is not None

    act = client.post(f"/api/v1/mappings/{m_id}/activate", headers=headers)
    assert act.status_code == 200
    assert act.json()["status"] == "active"
