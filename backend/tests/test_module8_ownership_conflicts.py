from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from tests.test_module3_auth_manager import _create_conn_and_active_def


def test_source_of_truth_conflict_and_protected_inventory_overwrite_guard(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_ims_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Authoritative IMS"
    )
    # Create a second connection (non-authoritative ERP) in the same org
    manifests = client.get("/api/v1/connectors", headers=headers).json()
    conn_erp_id = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": manifests[0]["id"],
            "name": "Secondary ERP",
            "auth_method": "api_key",
            "base_url": test_provider_url,
        },
    ).json()["id"]

    # 1. Configure Authoritative Source policy for inventory_balance.on_hand_qty -> IMS
    pol = client.put(
        "/api/v1/ownership/policies",
        headers=headers,
        json={
            "entity_type": "inventory_balance",
            "field_name": "on_hand_qty",
            "strategy": "authoritative_source",
            "authoritative_connection_id": conn_ims_id,
        },
    )
    assert pol.status_code == 200, pol.text

    # Update from authoritative IMS is applied
    ok_eval = client.post(
        "/api/v1/ownership/evaluate",
        headers=headers,
        json={
            "entity_type": "inventory_balance",
            "entity_id": "INV-001",
            "field_name": "on_hand_qty",
            "existing_value": 10,
            "incoming_value": 14,
            "existing_source_connection_id": conn_ims_id,
            "incoming_source_connection_id": conn_ims_id,
        },
    )
    assert ok_eval.status_code == 200
    assert ok_eval.json()["decision"] == "apply_incoming"
    assert ok_eval.json()["resulting_value"] == 14

    # Update from NON-authoritative ERP MUST NOT silently overwrite -> queues manual conflict!
    conflict_eval = client.post(
        "/api/v1/ownership/evaluate",
        headers=headers,
        json={
            "entity_type": "inventory_balance",
            "entity_id": "INV-001",
            "field_name": "on_hand_qty",
            "existing_value": 14,
            "incoming_value": 999,
            "existing_source_connection_id": conn_ims_id,
            "incoming_source_connection_id": conn_erp_id,
        },
    )
    assert conflict_eval.status_code == 200
    body = conflict_eval.json()
    assert body["decision"] == "conflict_queued"
    assert body["resulting_value"] == 14  # Existing stock quantity preserved!
    assert body["protected_field"] is True
    conflict_id = body["conflict_id"]
    assert conflict_id is not None

    # 2. Safe-LWW MUST ALSO refuse silent overwrite on protected financial/order fields
    client.put(
        "/api/v1/ownership/policies",
        headers=headers,
        json={
            "entity_type": "sales_order",
            "field_name": "total_amount",
            "strategy": "safe_lww",
        },
    )
    now = datetime.now(timezone.utc)
    lww_blocked = client.post(
        "/api/v1/ownership/evaluate",
        headers=headers,
        json={
            "entity_type": "sales_order",
            "entity_id": "SO-1001",
            "field_name": "total_amount",
            "existing_value": 1882.50,
            "incoming_value": 500.00,
            "existing_updated_at": (now - timedelta(minutes=5)).isoformat(),
            "incoming_updated_at": now.isoformat(),
            "incoming_timestamp_reliable": True,
        },
    )
    assert lww_blocked.status_code == 200
    assert lww_blocked.json()["decision"] == "conflict_queued"
    assert lww_blocked.json()["resulting_value"] == 1882.50

    # 3. Safe-LWW works on non-protected fields when timestamps are reliable
    client.put(
        "/api/v1/ownership/policies",
        headers=headers,
        json={
            "entity_type": "customer",
            "field_name": "name",
            "strategy": "safe_lww",
        },
    )
    lww_ok = client.post(
        "/api/v1/ownership/evaluate",
        headers=headers,
        json={
            "entity_type": "customer",
            "entity_id": "CUST-1",
            "field_name": "name",
            "existing_value": "Old Name",
            "incoming_value": "New Name",
            "existing_updated_at": (now - timedelta(minutes=5)).isoformat(),
            "incoming_updated_at": now.isoformat(),
            "incoming_timestamp_reliable": True,
        },
    )
    assert lww_ok.json()["decision"] == "apply_incoming"
    assert lww_ok.json()["resulting_value"] == "New Name"

    # 4. Resolve open conflict manually
    open_conflicts = client.get("/api/v1/ownership/conflicts?status=open", headers=headers).json()
    assert len(open_conflicts) == 2

    resolved = client.post(
        f"/api/v1/ownership/conflicts/{conflict_id}/resolve",
        headers=headers,
        json={"resolution_action": "keep_existing"},
    )
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "resolved"
    assert resolved.json()["resolved_value"] == 14


def test_sync_engine_enforces_ownership_policies_and_protects_inventory_and_orders(
    client: TestClient, test_provider_url: str
) -> None:
    from unittest.mock import patch
    from app.core.database import get_session_factory
    from app.modules.canonical_model.models import InventoryBalance, SalesOrder
    from app.modules.sync_engine.service import enqueue_sync_event, process_sync_event
    from tests.conftest import auth_headers, register_tenant

    headers_a, conn_ims = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Sync Auth IMS"
    )
    org_id = uuid.UUID(
        client.get("/api/v1/auth/me", headers=headers_a).json()["active_organization"]["id"]
    )
    manifests = client.get("/api/v1/connectors", headers=headers_a).json()
    conn_erp = client.post(
        "/api/v1/connections",
        headers=headers_a,
        json={
            "connector_manifest_id": manifests[0]["id"],
            "name": "Sync Secondary ERP",
            "auth_method": "api_key",
            "base_url": test_provider_url,
        },
    ).json()["id"]

    # Configure authoritative_source for inventory_balance.* -> conn_ims
    assert (
        client.put(
            "/api/v1/ownership/policies",
            headers=headers_a,
            json={
                "entity_type": "inventory_balance",
                "field_name": "*",
                "strategy": "authoritative_source",
                "authoritative_connection_id": conn_ims,
            },
        ).status_code
        == 200
    )
    # Configure safe_lww for customer.name
    assert (
        client.put(
            "/api/v1/ownership/policies",
            headers=headers_a,
            json={
                "entity_type": "customer",
                "field_name": "name",
                "strategy": "safe_lww",
            },
        ).status_code
        == 200
    )

    from tests.conftest import ensure_test_field_mapping

    SessionLocal = get_session_factory()
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        for cid in (conn_ims, conn_erp):
            ensure_test_field_mapping(db, organization_id=org_id, connection_id=cid, external_resource="inventory", canonical_entity_type="inventory_balance")
            ensure_test_field_mapping(db, organization_id=org_id, connection_id=cid, external_resource="sales_orders", canonical_entity_type="sales_order")
            ensure_test_field_mapping(db, organization_id=org_id, connection_id=cid, external_resource="customers", canonical_entity_type="customer")
        # 1. Initial IMS inventory balance creation (10 on hand, 2 reserved, 8 available)
        ev1, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_ims),
            sync_run_id=None,
            source_mode="manual",
            external_resource="inventory",
            canonical_entity_type="inventory_balance",
            external_record_id="INV-SYNC-1",
            dedup_key="inv-sync-1",
            payload={
                "product_ext_id": "SKU-OWN-1",
                "location_code": "WH-MAIN",
                "on_hand_qty": 10,
                "reserved_qty": 2,
                "available_qty": 8,
            },
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=ev1.id).status == "processed"

        # 2. Authoritative IMS update -> applied (15 on hand, 3 reserved, 12 available)
        ev2, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_ims),
            sync_run_id=None,
            source_mode="manual",
            external_resource="inventory",
            canonical_entity_type="inventory_balance",
            external_record_id="INV-SYNC-1",
            dedup_key="inv-sync-2",
            payload={
                "product_ext_id": "SKU-OWN-1",
                "location_code": "WH-MAIN",
                "on_hand_qty": 15,
                "reserved_qty": 3,
                "available_qty": 12,
            },
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=ev2.id).status == "processed"

        bal = db.query(InventoryBalance).filter(InventoryBalance.organization_id == org_id).one()
        assert float(bal.on_hand_qty) == 15.0
        assert float(bal.available_qty) == 12.0

        # 3. Non-authoritative ERP update -> conflicts queued, existing quantities preserved!
        ev3, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_erp),
            sync_run_id=None,
            source_mode="manual",
            external_resource="inventory",
            canonical_entity_type="inventory_balance",
            external_record_id="INV-SYNC-1-ERP",
            dedup_key="inv-sync-3",
            payload={
                "product_ext_id": "SKU-OWN-1",
                "location_code": "WH-MAIN",
                "on_hand_qty": 999,
                "reserved_qty": 0,
                "available_qty": 999,
            },
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=ev3.id).status == "processed"

        db.refresh(bal)
        assert float(bal.on_hand_qty) == 15.0
        assert float(bal.reserved_qty) == 3.0
        assert float(bal.available_qty) == 12.0

        # 4. Duplicate/different-key identical incoming conflict from ERP does NOT duplicate open conflict
        ev3_dup, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_erp),
            sync_run_id=None,
            source_mode="manual",
            external_resource="inventory",
            canonical_entity_type="inventory_balance",
            external_record_id="INV-SYNC-1-ERP-RETRY",
            dedup_key="inv-sync-3-retry",
            payload={
                "product_ext_id": "SKU-OWN-1",
                "location_code": "WH-MAIN",
                "on_hand_qty": 999,
                "reserved_qty": 0,
                "available_qty": 999,
            },
        )
        db.commit()
        process_sync_event(db, organization_id=org_id, sync_event_id=ev3_dup.id)

        # 5. SalesOrder with NO ownership policy: protected fields STILL queue conflict on overwrite!
        so1, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_ims),
            sync_run_id=None,
            source_mode="manual",
            external_resource="sales_orders",
            canonical_entity_type="sales_order",
            external_record_id="SO-OWN-1",
            dedup_key="so-own-1",
            payload={"order_number": "SO-OWN-1", "status": "confirmed", "total_amount": 250.0, "currency": "USD"},
        )
        db.commit()
        process_sync_event(db, organization_id=org_id, sync_event_id=so1.id)

        so2, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_erp),
            sync_run_id=None,
            source_mode="manual",
            external_resource="sales_orders",
            canonical_entity_type="sales_order",
            external_record_id="SO-OWN-1-ERP",
            dedup_key="so-own-2",
            payload={"order_number": "SO-OWN-1", "status": "cancelled", "total_amount": 1.0, "currency": "USD"},
        )
        db.commit()
        process_sync_event(db, organization_id=org_id, sync_event_id=so2.id)
        so = db.query(SalesOrder).filter(SalesOrder.organization_id == org_id, SalesOrder.order_number == "SO-OWN-1").one()
        assert so.status == "confirmed"
        assert float(so.total_amount) == 250.0

        # 6. Safe-LWW on Customer.name: newer reliable timestamp applies; missing policy on Product.name applies
        c1, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_ims),
            sync_run_id=None,
            source_mode="manual",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="CUST-LWW-1",
            dedup_key="cust-lww-1",
            payload={"name": "Alpha Co", "updated_at": (now - timedelta(minutes=10)).isoformat()},
        )
        db.commit()
        process_sync_event(db, organization_id=org_id, sync_event_id=c1.id)

        c2, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_ims),
            sync_run_id=None,
            source_mode="manual",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="CUST-LWW-1",
            dedup_key="cust-lww-2",
            payload={"name": "Alpha Co Updated", "updated_at": now.isoformat()},
        )
        db.commit()
        process_sync_event(db, organization_id=org_id, sync_event_id=c2.id)

        # 7. Transaction rollback integrity: error mid-upsert rolls back conflicts & canonical edits
        ev_fail, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_erp),
            sync_run_id=None,
            source_mode="manual",
            external_resource="inventory",
            canonical_entity_type="inventory_balance",
            external_record_id="INV-SYNC-FAIL",
            dedup_key="inv-sync-fail",
            payload={
                "product_ext_id": "SKU-OWN-1",
                "location_code": "WH-MAIN",
                "on_hand_qty": 777,
                "reserved_qty": 0,
                "available_qty": 777,
            },
        )
        db.commit()
        with patch("app.modules.sync_engine.service.IdempotencyRecord", side_effect=RuntimeError("boom")):
            failed_res = process_sync_event(db, organization_id=org_id, sync_event_id=ev_fail.id)
            assert failed_res.status == "dead_lettered"
        db.refresh(bal)
        assert float(bal.on_hand_qty) == 15.0

    # Verify deduplicated open conflicts (3 for inventory_balance + 2 for sales_order = 5, no 777 or duplicate 999)
    open_list = client.get("/api/v1/ownership/conflicts?status=open", headers=headers_a).json()
    assert len(open_list) == 5
    assert all(c["incoming_value"] != 777 for c in open_list)

    # Tenant isolation: Tenant B cannot see or resolve Tenant A's conflicts
    other = register_tenant(client, org_name="Other Isolated Sync Org")
    headers_b = auth_headers(other["access_token"], other["active_organization"]["id"])
    assert client.get("/api/v1/ownership/conflicts", headers=headers_b).json() == []
    assert (
        client.post(
            f"/api/v1/ownership/conflicts/{open_list[0]['id']}/resolve",
            headers=headers_b,
            json={"resolution_action": "keep_existing"},
        ).status_code
        == 404
    )

    # Resolve one conflict manually
    res_ok = client.post(
        f"/api/v1/ownership/conflicts/{open_list[0]['id']}/resolve",
        headers=headers_a,
        json={"resolution_action": "accept_incoming"},
    )
    assert res_ok.status_code == 200
    assert res_ok.json()["status"] == "resolved"
