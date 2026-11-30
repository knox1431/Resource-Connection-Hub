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

    blocked = client.post(f"/api/v1/mappings/{m_id}/activate", headers=headers)
    assert blocked.status_code == 400
    assert blocked.json()["error"]["code"] == "mapping_dry_run_required"
    retry = client.post(
        f"/api/v1/mappings/{m_id}/test", headers=headers,
        json={"sample_payload": {"ext_id": "CUST-9", "company_name": "Global Parts",
                                 "contact_email": "buyer@global.example", "vip_flag": "true"}},
    )
    assert retry.status_code == 200 and retry.json()["valid"], retry.text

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

    dry_run = client.post(
        f"/api/v1/mappings/{m_id}/test", headers=headers,
        json={"sample_payload": {"product_ext_id": "PROD-001", "location_code": "WH-MAIN",
                                 "on_hand_qty": 10, "reserved_qty": 2, "available_qty": 8}},
    )
    assert dry_run.status_code == 200 and dry_run.json()["valid"], dry_run.text
    act = client.post(f"/api/v1/mappings/{m_id}/activate", headers=headers)
    assert act.status_code == 200
    assert act.json()["status"] == "active"


def test_provider_payload_mapping_hubspot_odoo_and_erpnext(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Multi-Provider Map Conn"
    )

    # 1. HubSpot Deal nested properties.* + map_enum + to_number + iso_datetime
    hs_map = client.post(
        "/api/v1/mappings",
        headers=headers,
        json={
            "connection_id": conn_id,
            "external_resource": "deals",
            "canonical_entity_type": "sales_order",
            "rules": [
                {"source_field": "id", "target_field": "order_number", "transform": "to_string"},
                {
                    "source_field": "properties.dealstage",
                    "target_field": "status",
                    "transform": "map_enum",
                    # A won CRM opportunity is evidence of commercial intent, but it is not
                    # an order confirmation. Keep it non-executable until CRM/order policy
                    # or an operator confirms it in the order system.
                    "transform_args": {"map": {"closedwon": "draft", "closedlost": "cancelled"}, "default": "draft"},
                },
                {"source_field": "properties.amount", "target_field": "total_amount", "transform": "to_number"},
                {"source_field": "properties.deal_currency_code", "target_field": "currency", "default_value": "USD"},
                {"source_field": "properties.closedate", "target_field": "extensions.close_date", "transform": "iso_datetime"},
            ],
        },
    )
    assert hs_map.status_code == 201, hs_map.text
    hs_dry = client.post(
        f"/api/v1/mappings/{hs_map.json()['id']}/test",
        headers=headers,
        json={
            "sample_payload": {
                "id": "998877",
                "properties": {
                    "dealname": "Enterprise Rollout",
                    "dealstage": "closedwon",
                    "amount": "4500.50",
                    "deal_currency_code": "USD",
                    "closedate": "2026-12-01T15:30:00Z",
                },
            }
        },
    )
    assert hs_dry.status_code == 200
    hs_out = hs_dry.json()
    assert hs_out["valid"] is True, hs_out
    assert hs_out["canonical_output"]["order_number"] == "998877"
    assert hs_out["canonical_output"]["status"] == "draft"
    assert hs_out["canonical_output"]["total_amount"] == 4500.5
    assert hs_out["canonical_output"]["extensions"]["close_date"] == "2026-12-01T15:30:00+00:00"

    # 2. Odoo 18 stock.quant [id, name] tuple extraction + stock.picking datetime + res.partner false_to_null
    odoo_inv_map = client.post(
        "/api/v1/mappings",
        headers=headers,
        json={
            "connection_id": conn_id,
            "external_resource": "inventory",
            "canonical_entity_type": "inventory_balance",
            "rules": [
                {"source_field": "product_id[1]", "target_field": "product_ext_id", "transform": "trim"},
                {"source_field": "location_id[1]", "target_field": "location_code", "transform": "trim"},
                {"source_field": "quantity", "target_field": "on_hand_qty", "transform": "to_number"},
                {"source_field": "reserved_quantity", "target_field": "reserved_qty", "transform": "to_number"},
                {"source_field": "available_quantity", "target_field": "available_qty", "transform": "to_number"},
            ],
        },
    )
    assert odoo_inv_map.status_code == 201, odoo_inv_map.text
    odoo_inv_dry = client.post(
        f"/api/v1/mappings/{odoo_inv_map.json()['id']}/test",
        headers=headers,
        json={
            "sample_payload": {
                "id": 1,
                "product_id": [30, "[FURN_0789] Individual Workplace"],
                "location_id": [8, "WH/Stock"],
                "quantity": 16.0,
                "reserved_quantity": 2.0,
                "available_quantity": 14.0,
            }
        },
    )
    assert odoo_inv_dry.json()["valid"] is True
    assert odoo_inv_dry.json()["canonical_output"] == {
        "product_ext_id": "[FURN_0789] Individual Workplace",
        "location_code": "WH/Stock",
        "on_hand_qty": 16.0,
        "reserved_qty": 2.0,
        "available_qty": 14.0,
    }

    odoo_vendor_map = client.post(
        "/api/v1/mappings",
        headers=headers,
        json={
            "connection_id": conn_id,
            "external_resource": "vendors",
            "canonical_entity_type": "vendor",
            "rules": [
                {"source_field": "id", "target_field": "vendor_code", "transform": "to_string"},
                {"source_field": "name", "target_field": "name", "transform": "trim"},
                {"source_field": "email", "target_field": "contact_email", "transform": "false_to_null"},
            ],
        },
    )
    assert odoo_vendor_map.status_code == 201
    odoo_v_dry = client.post(
        f"/api/v1/mappings/{odoo_vendor_map.json()['id']}/test",
        headers=headers,
        json={"sample_payload": {"id": 50, "name": "Odoo In Private Limited", "email": False}},
    )
    assert odoo_v_dry.json()["valid"] is True
    assert odoo_v_dry.json()["canonical_output"]["contact_email"] is None

    odoo_gr_map = client.post(
        "/api/v1/mappings",
        headers=headers,
        json={
            "connection_id": conn_id,
            "external_resource": "goods_receipts",
            "canonical_entity_type": "goods_receipt",
            "rules": [
                {"source_field": "name", "target_field": "receipt_number", "transform": "trim"},
                {"source_field": "state", "target_field": "status", "transform": "trim"},
                {"source_field": "date_done", "target_field": "received_at", "transform": "iso_datetime"},
            ],
        },
    )
    assert odoo_gr_map.status_code == 201, odoo_gr_map.text
    odoo_gr_dry = client.post(
        f"/api/v1/mappings/{odoo_gr_map.json()['id']}/test",
        headers=headers,
        json={"sample_payload": {"name": "WH/IN/00002", "state": "done", "date_done": "2026-11-28 10:02:54"}},
    )
    assert odoo_gr_dry.json()["valid"] is True
    assert odoo_gr_dry.json()["canonical_output"]["received_at"] == "2026-11-28T10:02:54+00:00"

    # 3. ERPNext Purchase Order & Odoo Inventory Location canonical schemas
    erp_po_map = client.post(
        "/api/v1/mappings",
        headers=headers,
        json={
            "connection_id": conn_id,
            "external_resource": "purchase_orders",
            "canonical_entity_type": "purchase_order_reference",
            "rules": [
                {"source_field": "name", "target_field": "po_number", "transform": "trim"},
                {"source_field": "name", "target_field": "external_po_id", "transform": "trim"},
                {
                    "source_field": "status",
                    "target_field": "status",
                    "transform": "map_enum",
                    "transform_args": {"map": {"To Receive and Bill": "submitted", "Completed": "received"}, "default": "draft"},
                },
            ],
        },
    )
    assert erp_po_map.status_code == 201, erp_po_map.text
    erp_po_dry = client.post(
        f"/api/v1/mappings/{erp_po_map.json()['id']}/test",
        headers=headers,
        json={"sample_payload": {"name": "PUR-ORD-2026-00001", "status": "To Receive and Bill"}},
    )
    assert erp_po_dry.json()["valid"] is True
    assert erp_po_dry.json()["canonical_output"] == {
        "po_number": "PUR-ORD-2026-00001",
        "external_po_id": "PUR-ORD-2026-00001",
        "status": "submitted",
    }
