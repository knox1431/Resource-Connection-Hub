from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_session_factory
from app.modules.canonical_model.models import (
    ExternalRecordLink,
    GoodsReceipt,
    GoodsReceiptLine,
    InventoryBalance,
    InventoryLocation,
    Product,
    PurchaseOrderLine,
    PurchaseOrderReference,
    StockMovement,
)
from app.modules.sync_engine.service import enqueue_sync_event, process_sync_event
from tests.conftest import auth_headers, ensure_test_field_mapping, register_tenant
from tests.test_module1_connector_registry import _sample_test_provider_manifest


def _setup_gr_tenant(
    client: TestClient,
    test_provider_url: str,
    *,
    on_hand: Decimal = Decimal("10.0000"),
    reserved: Decimal = Decimal("4.0000"),
    po_qty_1: Decimal = Decimal("100.0000"),
    po_qty_2: Decimal = Decimal("50.0000"),
) -> dict:
    tenant = register_tenant(client, org_name=f"GR Corp {uuid.uuid4().hex[:6]}")
    org_id = uuid.UUID(tenant["active_organization"]["id"])
    headers = auth_headers(tenant["access_token"], str(org_id))

    m = client.post("/api/v1/connectors", headers=headers, json=_sample_test_provider_manifest("1.0.0")).json()
    conn = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": m["id"],
            "name": "IMS GR Conn",
            "auth_method": "api_key",
            "base_url": test_provider_url,
        },
    ).json()
    conn_id = uuid.UUID(conn["id"])

    session_factory = get_session_factory()
    with session_factory() as db:
        for ext_res, cet in (
            ("goods_receipts", "goods_receipt"),
            ("goods_receipt_lines", "goods_receipt_line"),
        ):
            ensure_test_field_mapping(
                db,
                organization_id=org_id,
                connection_id=conn_id,
                external_resource=ext_res,
                canonical_entity_type=cet,
            )
        loc = InventoryLocation(organization_id=org_id, code="WH-GR-1", name="GR Warehouse")
        p1 = Product(organization_id=org_id, sku="SKU-GR-A", name="Product A", uom="ea")
        p2 = Product(organization_id=org_id, sku="SKU-GR-B", name="Product B", uom="ea")
        db.add_all([loc, p1, p2])
        db.flush()

        bal1 = InventoryBalance(
            organization_id=org_id,
            product_id=p1.id,
            location_id=loc.id,
            on_hand_qty=on_hand,
            reserved_qty=reserved,
            available_qty=on_hand - reserved,
            uom="ea",
        )
        bal2 = InventoryBalance(
            organization_id=org_id,
            product_id=p2.id,
            location_id=loc.id,
            on_hand_qty=Decimal("0.0000"),
            reserved_qty=Decimal("0.0000"),
            available_qty=Decimal("0.0000"),
            uom="ea",
        )
        po = PurchaseOrderReference(
            organization_id=org_id,
            po_number=f"PO-GR-{uuid.uuid4().hex[:6]}",
            external_po_id="EXT-PO-1",
            status="submitted",
        )
        db.add_all([bal1, bal2, po])
        db.flush()

        pol1 = PurchaseOrderLine(
            organization_id=org_id,
            purchase_order_id=po.id,
            product_id=p1.id,
            sku=p1.sku,
            quantity=po_qty_1,
            uom="ea",
            unit_price=Decimal("10.0000"),
            line_total=po_qty_1 * Decimal("10.0000"),
        )
        pol2 = PurchaseOrderLine(
            organization_id=org_id,
            purchase_order_id=po.id,
            product_id=p2.id,
            sku=p2.sku,
            quantity=po_qty_2,
            uom="ea",
            unit_price=Decimal("20.0000"),
            line_total=po_qty_2 * Decimal("20.0000"),
        )
        db.add_all([pol1, pol2])
        db.flush()

        db.add_all(
            [
                ExternalRecordLink(
                    organization_id=org_id,
                    connection_id=conn_id,
                    external_resource="purchase_orders",
                    canonical_entity_type="purchase_order_reference",
                    canonical_entity_id=po.id,
                    external_record_id="EXT-PO-1",
                ),
                ExternalRecordLink(
                    organization_id=org_id,
                    connection_id=conn_id,
                    external_resource="purchase_order_lines",
                    canonical_entity_type="purchase_order_line",
                    canonical_entity_id=pol1.id,
                    external_record_id="EXT-POL-1",
                ),
                ExternalRecordLink(
                    organization_id=org_id,
                    connection_id=conn_id,
                    external_resource="purchase_order_lines",
                    canonical_entity_type="purchase_order_line",
                    canonical_entity_id=pol2.id,
                    external_record_id="EXT-POL-2",
                ),
            ]
        )
        db.commit()
        return {
            "headers": headers,
            "org_id": org_id,
            "conn_id": conn_id,
            "loc_id": loc.id,
            "p1_id": p1.id,
            "p2_id": p2.id,
            "po_id": po.id,
            "po_number": po.po_number,
            "pol1_id": pol1.id,
            "pol2_id": pol2.id,
        }


def _sync_event(
    db: Session,
    *,
    org_id: uuid.UUID,
    conn_id: uuid.UUID,
    resource: str,
    entity_type: str,
    ext_id: str,
    dedup_key: str,
    payload: dict,
):
    ev, _ = enqueue_sync_event(
        db,
        organization_id=org_id,
        connection_id=conn_id,
        sync_run_id=None,
        source_mode="manual",
        external_resource=resource,
        canonical_entity_type=entity_type,
        external_record_id=ext_id,
        dedup_key=dedup_key,
        payload=payload,
    )
    db.commit()
    return process_sync_event(db, organization_id=org_id, sync_event_id=ev.id)


def test_1_2_3_13_single_multiline_rejected_damaged_and_reservation_preservation(
    client: TestClient, test_provider_url: str
) -> None:
    env = _setup_gr_tenant(client, test_provider_url, on_hand=Decimal("10.0000"), reserved=Decimal("4.0000"))
    sf = get_session_factory()
    with sf() as db:
        res_gr = _sync_event(
            db,
            org_id=env["org_id"],
            conn_id=env["conn_id"],
            resource="goods_receipts",
            entity_type="goods_receipt",
            ext_id="GR-ML-1",
            dedup_key="gr-ml-1",
            payload={
                "receipt_number": "GR-ML-001",
                "purchase_order_ext_id": "EXT-PO-1",
                "location_code": "WH-GR-1",
                "status": "received",
            },
        )
        assert res_gr.status == "processed"

        # Line 1: received=20, accepted=15, rejected=3, damaged=2 -> +15 on_hand (10+15=25), reserved stays 4, avail=21
        res_l1 = _sync_event(
            db,
            org_id=env["org_id"],
            conn_id=env["conn_id"],
            resource="goods_receipt_lines",
            entity_type="goods_receipt_line",
            ext_id="GRL-ML-1",
            dedup_key="grl-ml-1",
            payload={
                "goods_receipt_ext_id": "GR-ML-1",
                "purchase_order_line_ext_id": "EXT-POL-1",
                "sku": "SKU-GR-A",
                "received_quantity": "20.0000",
                "accepted_quantity": "15.0000",
                "rejected_quantity": "3.0000",
                "damaged_quantity": "2.0000",
                "uom": "ea",
            },
        )
        assert res_l1.status == "processed"

        # Line 2: received=10, accepted=10, rejected=0, damaged=0 -> +10 on_hand for Product B
        res_l2 = _sync_event(
            db,
            org_id=env["org_id"],
            conn_id=env["conn_id"],
            resource="goods_receipt_lines",
            entity_type="goods_receipt_line",
            ext_id="GRL-ML-2",
            dedup_key="grl-ml-2",
            payload={
                "goods_receipt_ext_id": "GR-ML-1",
                "purchase_order_line_ext_id": "EXT-POL-2",
                "sku": "SKU-GR-B",
                "received_quantity": "10.0000",
                "accepted_quantity": "10.0000",
                "rejected_quantity": "0.0000",
                "damaged_quantity": "0.0000",
                "uom": "ea",
            },
        )
        assert res_l2.status == "processed"

        bal1 = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == env["org_id"],
                InventoryBalance.product_id == env["p1_id"],
            )
        ).scalar_one()
        assert bal1.on_hand_qty == Decimal("25.0000")
        assert bal1.reserved_qty == Decimal("4.0000")
        assert bal1.available_qty == Decimal("21.0000")

        bal2 = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == env["org_id"],
                InventoryBalance.product_id == env["p2_id"],
            )
        ).scalar_one()
        assert bal2.on_hand_qty == Decimal("10.0000")
        assert bal2.available_qty == Decimal("10.0000")

        mvs = db.execute(
            select(StockMovement).where(
                StockMovement.organization_id == env["org_id"],
                StockMovement.movement_type == "receipt",
            )
        ).scalars().all()
        assert len(mvs) == 2


def test_4_5_7_partial_receipts_duplicate_delivery_and_over_receipt_rejection(
    client: TestClient, test_provider_url: str
) -> None:
    """Section 6 exact example: PO=100; Receipt 1 (40 rec, 35 acc, 3 rej, 2 dmg) -> +35;
    Receipt 2 (60 rec, 58 acc, 2 rej, 0 dmg) -> +93 cumulative;
    Duplicate Receipt 2 -> no increment; Receipt 3 (1 rec) -> over-receipt rejected!
    """
    env = _setup_gr_tenant(client, test_provider_url, on_hand=Decimal("0.0000"), reserved=Decimal("0.0000"))
    sf = get_session_factory()
    with sf() as db:
        # Receipt 1
        assert (
            _sync_event(
                db,
                org_id=env["org_id"],
                conn_id=env["conn_id"],
                resource="goods_receipts",
                entity_type="goods_receipt",
                ext_id="GR-P1",
                dedup_key="gr-p1",
                payload={
                    "receipt_number": "GR-P-001",
                    "purchase_order_ext_id": "EXT-PO-1",
                    "location_code": "WH-GR-1",
                    "status": "received",
                },
            ).status
            == "processed"
        )
        assert (
            _sync_event(
                db,
                org_id=env["org_id"],
                conn_id=env["conn_id"],
                resource="goods_receipt_lines",
                entity_type="goods_receipt_line",
                ext_id="GRL-P1",
                dedup_key="grl-p1",
                payload={
                    "goods_receipt_ext_id": "GR-P1",
                    "purchase_order_line_ext_id": "EXT-POL-1",
                    "sku": "SKU-GR-A",
                    "received_quantity": "40",
                    "accepted_quantity": "35",
                    "rejected_quantity": "3",
                    "damaged_quantity": "2",
                    "uom": "ea",
                },
            ).status
            == "processed"
        )

        # Receipt 2
        assert (
            _sync_event(
                db,
                org_id=env["org_id"],
                conn_id=env["conn_id"],
                resource="goods_receipts",
                entity_type="goods_receipt",
                ext_id="GR-P2",
                dedup_key="gr-p2",
                payload={
                    "receipt_number": "GR-P-002",
                    "purchase_order_ext_id": "EXT-PO-1",
                    "location_code": "WH-GR-1",
                    "status": "received",
                },
            ).status
            == "processed"
        )
        assert (
            _sync_event(
                db,
                org_id=env["org_id"],
                conn_id=env["conn_id"],
                resource="goods_receipt_lines",
                entity_type="goods_receipt_line",
                ext_id="GRL-P2",
                dedup_key="grl-p2",
                payload={
                    "goods_receipt_ext_id": "GR-P2",
                    "purchase_order_line_ext_id": "EXT-POL-1",
                    "sku": "SKU-GR-A",
                    "received_quantity": "60",
                    "accepted_quantity": "58",
                    "rejected_quantity": "2",
                    "damaged_quantity": "0",
                    "uom": "ea",
                },
            ).status
            == "processed"
        )

        # 5: Duplicate event delivery of Receipt 2 (new dedup_key, same external_record_id) -> idempotent!
        dup = _sync_event(
            db,
            org_id=env["org_id"],
            conn_id=env["conn_id"],
            resource="goods_receipt_lines",
            entity_type="goods_receipt_line",
            ext_id="GRL-P2",
            dedup_key="grl-p2-redelivery",
            payload={
                "goods_receipt_ext_id": "GR-P2",
                "purchase_order_line_ext_id": "EXT-POL-1",
                "sku": "SKU-GR-A",
                "received_quantity": "60",
                "accepted_quantity": "58",
                "rejected_quantity": "2",
                "damaged_quantity": "0",
                "uom": "ea",
            },
        )
        assert dup.status in ("processed", "loop_prevented")

        bal = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == env["org_id"],
                InventoryBalance.product_id == env["p1_id"],
            )
        ).scalar_one()
        assert bal.on_hand_qty == Decimal("93.0000")

        # 7: Receipt 3 exceeding ordered quantity (100) must be rejected!
        assert (
            _sync_event(
                db,
                org_id=env["org_id"],
                conn_id=env["conn_id"],
                resource="goods_receipts",
                entity_type="goods_receipt",
                ext_id="GR-P3",
                dedup_key="gr-p3",
                payload={
                    "receipt_number": "GR-P-003",
                    "purchase_order_ext_id": "EXT-PO-1",
                    "location_code": "WH-GR-1",
                    "status": "received",
                },
            ).status
            == "processed"
        )
        over = _sync_event(
            db,
            org_id=env["org_id"],
            conn_id=env["conn_id"],
            resource="goods_receipt_lines",
            entity_type="goods_receipt_line",
            ext_id="GRL-P3",
            dedup_key="grl-p3",
            payload={
                "goods_receipt_ext_id": "GR-P3",
                "purchase_order_line_ext_id": "EXT-POL-1",
                "sku": "SKU-GR-A",
                "received_quantity": "1",
                "accepted_quantity": "1",
                "rejected_quantity": "0",
                "damaged_quantity": "0",
                "uom": "ea",
            },
        )
        assert over.status == "dead_lettered"
        assert "over_receipt" in (over.last_error_message or "") or "exceeds" in (over.last_error_message or "")

        bal_after = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == env["org_id"],
                InventoryBalance.product_id == env["p1_id"],
            )
        ).scalar_one()
        assert bal_after.on_hand_qty == Decimal("93.0000")


def test_6_concurrent_duplicate_receipt_processing_real_postgres(
    client: TestClient, test_provider_url: str
) -> None:
    env = _setup_gr_tenant(client, test_provider_url, on_hand=Decimal("5.0000"), reserved=Decimal("0.0000"))
    sf = get_session_factory()
    with sf() as db:
        assert (
            _sync_event(
                db,
                org_id=env["org_id"],
                conn_id=env["conn_id"],
                resource="goods_receipts",
                entity_type="goods_receipt",
                ext_id="GR-CONC",
                dedup_key="gr-conc",
                payload={
                    "receipt_number": "GR-CONC-001",
                    "purchase_order_ext_id": "EXT-PO-1",
                    "location_code": "WH-GR-1",
                    "status": "received",
                },
            ).status
            == "processed"
        )
        # Pre-enqueue 4 duplicate events with distinct dedup_keys for the same external_record_id
        event_ids: list[uuid.UUID] = []
        for idx in range(4):
            ev, _ = enqueue_sync_event(
                db,
                organization_id=env["org_id"],
                connection_id=env["conn_id"],
                sync_run_id=None,
                source_mode="manual",
                external_resource="goods_receipt_lines",
                canonical_entity_type="goods_receipt_line",
                external_record_id="GRL-CONC-1",
                dedup_key=f"grl-conc-{idx}",
                payload={
                    "goods_receipt_ext_id": "GR-CONC",
                    "purchase_order_line_ext_id": "EXT-POL-1",
                    "sku": "SKU-GR-A",
                    "received_quantity": "10",
                    "accepted_quantity": "10",
                    "rejected_quantity": "0",
                    "damaged_quantity": "0",
                    "uom": "ea",
                },
            )
            event_ids.append(ev.id)
        db.commit()

    def _worker(eid: uuid.UUID) -> str:
        with sf() as db:
            return process_sync_event(db, organization_id=env["org_id"], sync_event_id=eid).status

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(_worker, event_ids))

    assert all(s in ("processed", "loop_prevented") for s in statuses), statuses
    with sf() as db:
        bal = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == env["org_id"],
                InventoryBalance.product_id == env["p1_id"],
            )
        ).scalar_one()
        assert bal.on_hand_qty == Decimal("15.0000")
        mvs = db.execute(
            select(StockMovement).where(
                StockMovement.organization_id == env["org_id"],
                StockMovement.movement_type == "receipt",
            )
        ).scalars().all()
        assert len(mvs) == 1


def test_8_9_10_11_12_validation_cross_tenant_missing_balance_and_rollback(
    client: TestClient, test_provider_url: str
) -> None:
    env = _setup_gr_tenant(client, test_provider_url, on_hand=Decimal("10.0000"), reserved=Decimal("0.0000"))
    sf = get_session_factory()

    with sf() as db:
        # 8a: Orphan GoodsReceipt without valid PO fails closed
        orphan_gr = _sync_event(
            db,
            org_id=env["org_id"],
            conn_id=env["conn_id"],
            resource="goods_receipts",
            entity_type="goods_receipt",
            ext_id="GR-ORPHAN",
            dedup_key="gr-orphan",
            payload={
                "receipt_number": "GR-ORPHAN-1",
                "po_number": "PO-DOES-NOT-EXIST",
                "location_code": "WH-GR-1",
                "status": "received",
            },
        )
        assert orphan_gr.status == "dead_lettered"

        # Valid parent GR
        assert (
            _sync_event(
                db,
                org_id=env["org_id"],
                conn_id=env["conn_id"],
                resource="goods_receipts",
                entity_type="goods_receipt",
                ext_id="GR-VAL",
                dedup_key="gr-val",
                payload={
                    "receipt_number": "GR-VAL-1",
                    "purchase_order_ext_id": "EXT-PO-1",
                    "location_code": "WH-GR-1",
                    "status": "received",
                },
            ).status
            == "processed"
        )

        # 8b: Invalid product-to-PO-line mapping (EXT-POL-1 is SKU-GR-A, payload sends SKU-GR-B)
        bad_prod = _sync_event(
            db,
            org_id=env["org_id"],
            conn_id=env["conn_id"],
            resource="goods_receipt_lines",
            entity_type="goods_receipt_line",
            ext_id="GRL-BAD-PROD",
            dedup_key="grl-bad-prod",
            payload={
                "goods_receipt_ext_id": "GR-VAL",
                "purchase_order_line_ext_id": "EXT-POL-1",
                "sku": "SKU-GR-B",
                "received_quantity": "5",
                "accepted_quantity": "5",
                "uom": "ea",
            },
        )
        assert bad_prod.status == "dead_lettered"

        # 11: Missing accepted_quantity or negative/excess quantities rejected
        missing_acc = _sync_event(
            db,
            org_id=env["org_id"],
            conn_id=env["conn_id"],
            resource="goods_receipt_lines",
            entity_type="goods_receipt_line",
            ext_id="GRL-NO-ACC",
            dedup_key="grl-no-acc",
            payload={
                "goods_receipt_ext_id": "GR-VAL",
                "purchase_order_line_ext_id": "EXT-POL-1",
                "sku": "SKU-GR-A",
                "received_quantity": "5",
                "uom": "ea",
            },
        )
        assert missing_acc.status == "dead_lettered"

        # 10 & 12: Missing InventoryBalance rolls back GoodsReceiptLine atomically (no partial commit!)
        bal_p2 = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == env["org_id"],
                InventoryBalance.product_id == env["p2_id"],
            )
        ).scalar_one()
        db.delete(bal_p2)
        db.commit()

        no_bal = _sync_event(
            db,
            org_id=env["org_id"],
            conn_id=env["conn_id"],
            resource="goods_receipt_lines",
            entity_type="goods_receipt_line",
            ext_id="GRL-NO-BAL",
            dedup_key="grl-no-bal",
            payload={
                "goods_receipt_ext_id": "GR-VAL",
                "purchase_order_line_ext_id": "EXT-POL-2",
                "sku": "SKU-GR-B",
                "received_quantity": "5",
                "accepted_quantity": "5",
                "uom": "ea",
            },
        )
        assert no_bal.status == "dead_lettered"
        assert (
            db.execute(
                select(GoodsReceiptLine).where(GoodsReceiptLine.organization_id == env["org_id"])
            ).scalar_one_or_none()
            is None
        )

    # 9: Cross-tenant receipt rejection (Tenant B cannot reference Tenant A's PO)
    env_b = _setup_gr_tenant(client, test_provider_url)
    with sf() as db:
        cross_gr = _sync_event(
            db,
            org_id=env_b["org_id"],
            conn_id=env_b["conn_id"],
            resource="goods_receipts",
            entity_type="goods_receipt",
            ext_id="GR-CROSS",
            dedup_key="gr-cross",
            payload={
                "receipt_number": "GR-CROSS-1",
                "po_number": env["po_number"],
                "location_code": "WH-GR-1",
                "status": "received",
            },
        )
        assert cross_gr.status == "dead_lettered"
