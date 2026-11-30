"""Phase 6: Historical Data Foundation, Data Quality, Collection Visibility & Tombstone Tests."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import uuid
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.core.database import get_session_factory
from app.modules.governance.history_service import (
    record_historical_event,
    record_inventory_snapshot,
)
from scripts.provision_platform_admin import provision_platform_admin
from tests.conftest import auth_headers, register_tenant


def test_historical_event_idempotency_quality_unit_norm_and_late_events(client: TestClient):
    t1 = register_tenant(client, org_name="Hist Org 1", email="hist1@example.com")
    t2 = register_tenant(client, org_name="Hist Org 2", email="hist2@example.com")
    h1 = auth_headers(t1["access_token"])
    h2 = auth_headers(t2["access_token"])

    prod = client.post(
        "/api/v1/canonical/products",
        headers=h1,
        json={"sku": "H-SKU-1", "name": "Pump", "uom": "ea", "unit_cost": "45.00", "currency": "USD"},
    ).json()
    loc = client.post(
        "/api/v1/canonical/inventory-locations",
        headers=h1,
        json={"code": "WH-H1", "name": "Main", "location_type": "warehouse"},
    ).json()
    org1_id = uuid.UUID(prod["organization_id"])
    prod_id = uuid.UUID(prod["id"])
    loc_id = uuid.UUID(loc["id"])

    # Inventory balance upsert automatically records an InventorySnapshot
    bal_resp = client.put(
        "/api/v1/canonical/inventory-balances",
        headers=h1,
        json={
            "product_id": str(prod_id),
            "location_id": str(loc_id),
            "on_hand_qty": "25",
            "reserved_qty": "5",
            "available_qty": "20",
            "uom": "pcs",
        },
    )
    assert bal_resp.status_code == 200, bal_resp.text

    snaps = client.get("/api/v1/governance/inventory-snapshots", headers=h1).json()
    assert len(snaps) == 1
    assert snaps[0]["original_unit"] == "pcs"
    assert snaps[0]["normalized_unit"] == "each"
    assert snaps[0]["available_qty"] == 20.0

    # Tenant 2 cannot see Tenant 1's snapshots
    assert client.get("/api/v1/governance/inventory-snapshots", headers=h2).json() == []

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        # Idempotent event ingestion + unit normalization
        ev1 = record_historical_event(
            db,
            organization_id=org1_id,
            domain="sales",
            event_type="sales_order.line_created",
            canonical_entity_type="sales_order_line",
            product_id=prod_id,
            sku="H-SKU-1",
            idempotency_key="sales-evt-1",
            observation_at=datetime.now(timezone.utc),
            quantity=3,
            unit="pcs",
            unit_price=45,
            currency="USD",
        )
        ev1_dup = record_historical_event(
            db,
            organization_id=org1_id,
            domain="sales",
            event_type="sales_order.line_created",
            canonical_entity_type="sales_order_line",
            product_id=prod_id,
            sku="H-SKU-1",
            idempotency_key="sales-evt-1",
            observation_at=datetime.now(timezone.utc),
            quantity=3,
            unit="pcs",
            unit_price=45,
            currency="USD",
        )
        assert ev1 is not None and ev1_dup is not None
        assert ev1.id == ev1_dup.id
        assert ev1.normalized_unit == "each"
        assert ev1.original_unit == "pcs"
        assert ev1.data_quality_status == "valid"

        # Late-arriving event (>24h old)
        late_ev = record_historical_event(
            db,
            organization_id=org1_id,
            domain="procurement",
            event_type="goods_receipt.received",
            canonical_entity_type="goods_receipt",
            product_id=prod_id,
            sku="H-SKU-1",
            idempotency_key="proc-late-1",
            observation_at=datetime.now(timezone.utc) - timedelta(days=3),
            quantity=10,
            unit="ea",
        )
        assert late_ev is not None
        assert late_ev.is_late_event is True
        assert "late_arriving_event" in late_ev.quality_issues
        assert late_ev.data_quality_status == "warning"

        # Invalid negative quantity is quarantined (preserved, not silently dropped!)
        bad_ev = record_historical_event(
            db,
            organization_id=org1_id,
            domain="sales",
            event_type="sales_order.line_created",
            canonical_entity_type="sales_order_line",
            idempotency_key="bad-sales-1",
            observation_at=None,
            quantity=-5,
            unit_price=10,
        )
        assert bad_ev is not None
        assert bad_ev.data_quality_status == "quarantined"
        assert "invalid_negative_quantity" in bad_ev.quality_issues
        assert "missing_observation_timestamp" in bad_ev.quality_issues
        assert "missing_product_identifier" in bad_ev.quality_issues
        db.commit()

    # Coverage endpoint reports real counts and quality issues
    cov = client.get("/api/v1/governance/coverage", headers=h1).json()
    assert cov["historical_events_count"] >= 3
    assert cov["inventory_snapshots_count"] == 1
    assert cov["data_quality_issues_count"] >= 2
    assert cov["domains"]["sales"]["records_count"] >= 2
    assert cov["domains"]["inventory"]["records_count"] >= 1


def test_collected_data_ai_gating_and_deleted_tombstone_prevents_reingestion(client: TestClient):
    t1 = register_tenant(client, org_name="Gov Sync Org", email="govsync@example.com")
    h1 = auth_headers(t1["access_token"])

    sa_email = f"gov_sa_{uuid.uuid4().hex[:6]}@oswarteck.com"
    provision_platform_admin(email=sa_email, password="OswarGov#2026")
    sa_tok = client.post("/api/v1/super-admin/auth/login", json={"email": sa_email, "password": "OswarGov#2026"}).json()["access_token"]
    h_sa = auth_headers(sa_tok)

    manifest = client.post(
        "/api/v1/connectors",
        headers=h1,
        json={
            "connector_key": "generic-rest",
            "provider_name": "Generic REST",
            "product_name": "Generic REST",
            "product_version": "1.0",
            "connector_version": "1.0.0",
            "category": "erp",
            "auth_methods": ["bearer_token"],
            "supported_resources": [{"name": "customers", "endpoint_path": "/api/customers", "operations": ["read", "list"]}],
            "supported_operations": ["read", "list"],
            "read_write_capabilities": {"customers": {"read": True, "write": False}},
            "pagination_capabilities": {"strategies": ["cursor"]},
            "webhook_capabilities": {"supported": False},
            "polling_capabilities": {"supported": True},
            "rate_limit_behavior": {"requests_per_minute": 100},
        },
    ).json()
    with patch("app.modules.integration_engine.service.validate_outbound_url", side_effect=lambda u, **kw: u):
        conn = client.post(
            "/api/v1/connections",
            headers=h1,
            json={
                "connector_manifest_id": manifest["id"],
                "name": "Gov REST Conn",
                "base_url": "https://gov.example.com",
                "auth_method": "bearer_token",
                "is_test_provider": False,
            },
        ).json()
        client.post(f"/api/v1/connections/{conn['id']}/credentials", headers=h1, json={"bearer_token": "tok"})
        client.post(f"/api/v1/connections/{conn['id']}/definitions/from-adapter", headers=h1)

    m = client.post(
        "/api/v1/mappings",
        headers=h1,
        json={
            "connection_id": conn["id"],
            "external_resource": "customers",
            "canonical_entity_type": "customer",
            "rules": [
                {"source_field": "code", "target_field": "customer_code", "required": True},
                {"source_field": "name", "target_field": "name", "required": True},
            ],
        },
    ).json()
    client.post(f"/api/v1/mappings/{m['id']}/review", headers=h1, json={"decision": "approved"})
    dry_run = client.post(
        f"/api/v1/mappings/{m['id']}/test", headers=h1,
        json={"sample_payload": {"code": "C-1", "name": "Fixture Customer"}},
    )
    assert dry_run.status_code == 200 and dry_run.json()["valid"], dry_run.text
    client.post(f"/api/v1/mappings/{m['id']}/activate", headers=h1)

    page = MagicMock(status_code=200, content=b"{}", headers={})
    page.json.return_value = {
        "items": [
            {"id": "EXT-DEL-1", "code": "DEL-C1", "name": "Erase Me"},
            {"id": "EXT-KEEP-1", "code": "KEEP-C1", "name": "Keep Me"},
        ],
        "next_cursor": None,
    }
    with (
        patch("app.modules.integration_engine.http_client.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch("app.modules.integration_engine.http_client._send_single_request", return_value=(200, page.json.return_value, {})),
    ):
        sync_res = client.post(
            "/api/v1/sync/runs",
            headers=h1,
            json={
                "connection_id": conn["id"],
                "external_resource": "customers",
                "resource_operation_name": "list_customers",
                "canonical_entity_type": "customer",
                "direction": "inbound",
                "sync_mode": "full",
            },
        )
    assert sync_res.status_code == 201, sync_res.text

    # Before AI authorization: collected-data shows operational_integration only
    col1 = client.get("/api/v1/governance/collected-data?canonical_entity=customer", headers=h1).json()
    assert col1["total"] == 2
    assert all(i["ai_processing_authorized"] is False for i in col1["items"])
    assert all(i["collection_purpose"] == "operational_integration" for i in col1["items"])

    # Enable AI authorization via governance policy
    pol_res = client.put(
        "/api/v1/governance/policies",
        headers=h1,
        json={
            "entity_type": "customer",
            "sensitive_field_exclusions": ["email"],
            "retention_days": 180,
            "ai_processing_authorized": True,
            "ai_allowed_purposes": ["demand_forecasting"],
        },
    )
    assert pol_res.status_code == 200
    col2 = client.get("/api/v1/governance/collected-data?purpose=ai", headers=h1).json()
    assert col2["total"] == 2
    assert all(i["ai_processing_authorized"] is True for i in col2["items"])

    # Delete EXT-DEL-1 via Phase 5 Deletion Ticket
    del_item = next(i for i in col2["items"] if i["external_record_id"] == "EXT-DEL-1")
    ticket = client.post(
        "/api/v1/governance/deletion-requests",
        headers=h1,
        json={
            "scope_type": "entity",
            "entity_type": "customer",
            "entity_id": del_item["canonical_entity_id"],
            "reason": "Customer requested erasure",
        },
    ).json()
    res_del = client.post(f"/api/v1/super-admin/deletion-requests/{ticket['id']}/approve", headers=h_sa)
    assert res_del.status_code == 200
    assert res_del.json()["status"] == "resolved"

    # Re-syncing EXT-DEL-1 must NOT re-ingest the deleted record (tombstone protection)!
    with (
        patch("app.modules.integration_engine.http_client.validate_outbound_url", side_effect=lambda u, **kw: u),
        patch("app.modules.integration_engine.http_client._send_single_request", return_value=(200, page.json.return_value, {})),
    ):
        resync = client.post(
            "/api/v1/sync/runs",
            headers=h1,
            json={
                "connection_id": conn["id"],
                "external_resource": "customers",
                "resource_operation_name": "list_customers",
                "canonical_entity_type": "customer",
                "direction": "inbound",
                "sync_mode": "full",
            },
        )
    assert resync.status_code == 201
    customers_after = client.get("/api/v1/canonical/customers", headers=h1).json()
    codes = {c["customer_code"] for c in customers_after}
    assert "DEL-C1" not in codes
    assert "KEEP-C1" in codes
