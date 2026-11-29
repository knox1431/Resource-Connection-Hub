from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory
from app.modules.audit.models import AuditEvent
from app.modules.canonical_model.models import (
    Contact,
    Customer,
    GoodsReceipt,
    GoodsReceiptLine,
    InventoryBalance,
    InventoryLocation,
    Product,
    PurchaseOrderLine,
    PurchaseOrderReference,
    SalesOrder,
    Vendor,
)
from app.modules.sync_engine.service import enqueue_sync_event, process_sync_event
from tests.conftest import auth_headers, ensure_test_field_mapping, register_tenant
from tests.test_module3_auth_manager import _create_conn_and_active_def


ALL_11_ENTITIES = [
    ("customers", "customer", Customer, {"name": "Cust 1"}),
    ("products", "product", Product, {"sku": "SKU-1", "name": "Prod 1"}),
    ("inventory", "inventory_balance", InventoryBalance, {"product_ext_id": "SKU-1", "location_code": "WH-1", "on_hand_qty": 10}),
    ("sales_orders", "sales_order", SalesOrder, {"order_number": "SO-1", "status": "confirmed", "total_amount": 50}),
    ("purchase_orders", "purchase_order_reference", PurchaseOrderReference, {"po_number": "PO-1", "status": "open"}),
    ("purchase_order_lines", "purchase_order_line", PurchaseOrderLine, {"po_number": "PO-1", "quantity": 2, "unit_price": 10}),
    ("goods_receipts", "goods_receipt", GoodsReceipt, {"receipt_number": "GR-1", "status": "done"}),
    ("goods_receipt_lines", "goods_receipt_line", GoodsReceiptLine, {"receipt_number": "GR-1", "received_quantity": 2}),
    ("contacts", "contact", Contact, {"full_name": "Contact 1"}),
    ("vendors", "vendor", Vendor, {"vendor_code": "V-1", "name": "Vendor 1"}),
    ("locations", "inventory_location", InventoryLocation, {"code": "WH-1", "name": "Warehouse 1"}),
]


@pytest.mark.parametrize("resource,entity_type,model_cls,payload", ALL_11_ENTITIES)
def test_1_to_9_missing_mapping_rejected_for_all_11_canonical_entities(
    client: TestClient,
    test_provider_url: str,
    resource: str,
    entity_type: str,
    model_cls: type,
    payload: dict,
) -> None:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name=f"NoMap-{entity_type}"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    SessionLocal = get_session_factory()

    with SessionLocal() as db:
        ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_id),
            sync_run_id=None,
            source_mode="manual",
            external_resource=resource,
            canonical_entity_type=entity_type,
            external_record_id=f"EXT-{entity_type}-1",
            dedup_key=f"nomap:{entity_type}:1",
            payload=payload,
        )
        db.commit()
        res = process_sync_event(db, organization_id=org_id, sync_event_id=ev.id)
        assert res.status == "dead_lettered"
        assert res.last_error_category == "validation_error"
        assert "No active field mapping configured" in (res.last_error_message or "")

        # Zero canonical records created
        assert db.execute(select(model_cls).where(model_cls.organization_id == org_id)).scalars().all() == []

        # AuditEvent recorded with sync_mapping_required
        audit = db.execute(
            select(AuditEvent).where(
                AuditEvent.organization_id == org_id,
                AuditEvent.event_id == ev.id,
                AuditEvent.operation == "sync.event.process",
                AuditEvent.result == "failure",
            )
        ).scalar_one()
        assert audit.details["error_code"] == "sync_mapping_required"
        assert audit.details["canonical_entity_type"] == entity_type
        assert audit.details["external_resource"] == resource


def test_10_11_12_18_unknown_fields_and_validation_failures_do_not_corrupt_canonical_data(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="ValConn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    SessionLocal = get_session_factory()

    with SessionLocal() as db:
        ensure_test_field_mapping(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_id),
            external_resource="customers",
            canonical_entity_type="customer",
        )
        ensure_test_field_mapping(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_id),
            external_resource="inventory",
            canonical_entity_type="inventory_balance",
        )
        ensure_test_field_mapping(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_id),
            external_resource="purchase_orders",
            canonical_entity_type="purchase_order_reference",
            rules=[
                {"source_field": "po_number", "target_field": "po_number", "transform": "trim"},
                {"source_field": "status", "target_field": "status", "transform": "trim"},
                {"source_field": "total_amount", "target_field": "total_amount", "transform": "to_number"},
                {"source_field": "expected_delivery_at", "target_field": "expected_delivery_at", "transform": "iso_datetime"},
            ],
        )
        db.commit()

        # 10. Unknown optional provider fields remain in unknown_fields, not canonical columns
        ev_ok, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_id),
            sync_run_id=None,
            source_mode="manual",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="CUST-UNK-1",
            dedup_key="unk-1",
            payload={"customer_code": "C-UNK", "name": "Valid Co", "evil_extra": {"nested": 123}},
        )
        db.commit()
        r_ok = process_sync_event(db, organization_id=org_id, sync_event_id=ev_ok.id)
        assert r_ok.status == "processed"
        cust = db.execute(select(Customer).where(Customer.organization_id == org_id)).scalar_one()
        assert cust.name == "Valid Co"
        assert cust.unknown_fields["evil_extra"] == {"nested": 123}

        # 11. Missing required mapped field -> dead_lettered & 18. does not partially update existing Customer
        ev_miss, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_id),
            sync_run_id=None,
            source_mode="manual",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="CUST-UNK-1",
            dedup_key="miss-req-1",
            payload={"customer_code": "C-UNK", "email": "new@example.com"},
        )
        db.commit()
        r_miss = process_sync_event(db, organization_id=org_id, sync_event_id=ev_miss.id)
        assert r_miss.status == "dead_lettered"
        db.refresh(cust)
        assert cust.email is None

        # 12. Invalid decimal, date, boolean->number coercion, and nested dict->scalar rejected
        malformed_cases = [
            ("inventory", "inventory_balance", {"product_ext_id": "S1", "location_code": "W1", "on_hand_qty": "not-a-num"}),
            ("inventory", "inventory_balance", {"product_ext_id": "S1", "location_code": "W1", "on_hand_qty": True}),
            ("purchase_orders", "purchase_order_reference", {"po_number": "PO-1", "status": "open", "expected_delivery_at": "not-a-date"}),
            ("customers", "customer", {"name": {"nested": "dict"}}),
        ]
        for idx, (res_name, etype, bad_payload) in enumerate(malformed_cases):
            ev_bad, _ = enqueue_sync_event(
                db,
                organization_id=org_id,
                connection_id=uuid.UUID(conn_id),
                sync_run_id=None,
                source_mode="manual",
                external_resource=res_name,
                canonical_entity_type=etype,
                external_record_id=f"BAD-{idx}",
                dedup_key=f"bad-{idx}",
                payload=bad_payload,
            )
            db.commit()
            r_bad = process_sync_event(db, organization_id=org_id, sync_event_id=ev_bad.id)
            assert r_bad.status == "dead_lettered", f"Case {idx} should fail: {r_bad}"
            assert r_bad.last_error_category == "validation_error"


def test_13_14_17_20_invalid_target_high_impact_review_cross_tenant_and_replay_idempotency(
    client: TestClient, test_provider_url: str
) -> None:
    headers_a, conn_a = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="TenantA Map"
    )
    org_a = uuid.UUID(headers_a["X-Organization-ID"])

    # Tenant B creates an active mapping for ("customers", "customer")
    headers_b, conn_b = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="TenantB Map"
    )
    org_b = uuid.UUID(headers_b["X-Organization-ID"])
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        ensure_test_field_mapping(
            db,
            organization_id=org_b,
            connection_id=uuid.UUID(conn_b),
            external_resource="customers",
            canonical_entity_type="customer",
        )
        db.commit()

    # 13. Invalid mapping target field rejected on activation
    bad_m = client.post(
        "/api/v1/mappings",
        headers=headers_a,
        json={
            "connection_id": conn_a,
            "external_resource": "customers",
            "canonical_entity_type": "customer",
            "rules": [
                {"source_field": "name", "target_field": "name", "transform": "trim"},
                {"source_field": "x", "target_field": "nonexistent_col", "transform": "none"},
            ],
        },
    ).json()
    assert bad_m["is_valid"] is False
    assert client.post(f"/api/v1/mappings/{bad_m['id']}/activate", headers=headers_a).status_code == 400

    # 14. High-impact mapping review and activation enforcement
    hi_m = client.post(
        "/api/v1/mappings",
        headers=headers_a,
        json={
            "connection_id": conn_a,
            "external_resource": "inventory",
            "canonical_entity_type": "inventory_balance",
            "rules": [
                {"source_field": "sku", "target_field": "product_ext_id", "transform": "trim"},
                {"source_field": "loc", "target_field": "location_code", "transform": "trim"},
                {"source_field": "qty", "target_field": "on_hand_qty", "transform": "to_number"},
            ],
        },
    ).json()
    assert hi_m["requires_review"] is True
    assert client.post(f"/api/v1/mappings/{hi_m['id']}/activate", headers=headers_a).status_code == 400

    # 17. Cross-tenant mapping isolation: Tenant A event cannot use Tenant B's mapping
    with SessionLocal() as db:
        ev_xt, _ = enqueue_sync_event(
            db,
            organization_id=org_a,
            connection_id=uuid.UUID(conn_a),
            sync_run_id=None,
            source_mode="manual",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="XT-1",
            dedup_key="xt-1",
            payload={"name": "Cross Tenant"},
        )
        db.commit()
        r_xt = process_sync_event(db, organization_id=org_a, sync_event_id=ev_xt.id)
        assert r_xt.status == "dead_lettered"
        assert "No active field mapping configured" in (r_xt.last_error_message or "")

        # 20. Duplicate / replayed event preserves idempotency once active mapping exists
        ensure_test_field_mapping(
            db,
            organization_id=org_a,
            connection_id=uuid.UUID(conn_a),
            external_resource="customers_idem",
            canonical_entity_type="customer",
        )
        ev_id, dedup_flag = enqueue_sync_event(
            db,
            organization_id=org_a,
            connection_id=uuid.UUID(conn_a),
            sync_run_id=None,
            source_mode="manual",
            external_resource="customers_idem",
            canonical_entity_type="customer",
            external_record_id="IDEM-4F2",
            dedup_key="idem-4f2",
            payload={"customer_code": "C-4F2", "name": "Idem Co"},
        )
        assert dedup_flag is False
        _, dedup_flag2 = enqueue_sync_event(
            db,
            organization_id=org_a,
            connection_id=uuid.UUID(conn_a),
            sync_run_id=None,
            source_mode="manual",
            external_resource="customers_idem",
            canonical_entity_type="customer",
            external_record_id="IDEM-4F2",
            dedup_key="idem-4f2",
            payload={"customer_code": "C-4F2", "name": "Idem Co"},
        )
        assert dedup_flag2 is True
        db.commit()
        assert process_sync_event(db, organization_id=org_a, sync_event_id=ev_id.id).status == "processed"
        assert process_sync_event(db, organization_id=org_a, sync_event_id=ev_id.id).status == "processed"
        assert db.execute(select(Customer).where(Customer.organization_id == org_a, Customer.customer_code == "C-4F2")).scalars().all().__len__() == 1
