from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory
from app.modules.canonical_model.models import (
    ExternalRecordLink,
    InventoryBalance,
    InventoryLocation,
    Product,
    PurchaseOrderLine,
    PurchaseOrderReference,
    Reservation,
    SalesOrder,
    SalesOrderLine,
    StockMovement,
)
from app.modules.sync_engine.service import enqueue_sync_event, process_sync_event
from app.modules.workflow_engine.models import WorkflowExecution
from app.modules.workflow_engine.service import reconcile_procurement_lifecycle
from tests.conftest import auth_headers, ensure_test_field_mapping, register_tenant
from tests.test_module1_connector_registry import _sample_test_provider_manifest
from tests.test_phase4h3_procurement_lifecycle_closure import _ingest, _setup_full_o2p_for_receipts


def test_1_2_3_4_5_8_receipt_allocation_prevents_competing_order_stealing_and_no_duplicates(
    client: TestClient, test_provider_url: str
) -> None:
    """1, 2, 3, 4, 5, 8:
    - Order 1 orders 10 of SKU1 (2 in stock -> 2 reserved initially, 8 shortage PO).
    - Receipt of 8 accepted units allocates ONLY the remaining 8 to Order 1 (total reserved = 10, no duplicate of initial 2).
    - Duplicate receipt event cannot allocate twice.
    - Order 1 status becomes 'inventory_reserved' (NOT 'fulfilled').
    - Competing Order 2 starting O2P for SKU1 sees available_qty == 0 and cannot steal Order 1's received stock!
    """
    env = _setup_full_o2p_for_receipts(
        client, test_provider_url, q1_order=10, q1_stock=2, q2_order=8, q2_stock=3
    )
    sf = get_session_factory()

    with sf() as db:
        # Before receipt: Order 1 has initial reservation of 2 for SKU1
        sol1 = db.execute(
            select(SalesOrderLine).where(
                SalesOrderLine.sales_order_id == env["order_id"],
                SalesOrderLine.sku == env["pol1_sku"],
            )
        ).scalar_one()
        init_res = db.execute(
            select(Reservation).where(
                Reservation.sales_order_id == env["order_id"],
                Reservation.sales_order_line_id == sol1.id,
            )
        ).scalars().all()
        assert sum((r.quantity for r in init_res), Decimal("0")) == Decimal("2.0000")

        assert (
            _ingest(
                db,
                env["org_id"],
                env["conn_id"],
                "goods_receipts",
                "goods_receipt",
                "GR-ALLOC-1",
                "gr-alloc-1",
                {
                    "receipt_number": "GR-ALLOC-001",
                    "po_number": env["po_number"],
                    "location_code": env["loc_code"],
                    "status": "received",
                },
            ).status
            == "processed"
        )
        # Receive full PO quantities (8 of SKU1, 5 of SKU2)
        for idx, (sku, qty) in enumerate([(env["pol1_sku"], env["pol1_qty"]), (env["pol2_sku"], env["pol2_qty"])], start=1):
            assert (
                _ingest(
                    db,
                    env["org_id"],
                    env["conn_id"],
                    "goods_receipt_lines",
                    "goods_receipt_line",
                    f"GRL-ALLOC-{idx}",
                    f"grl-alloc-{idx}",
                    {
                        "goods_receipt_ext_id": "GR-ALLOC-1",
                        "sku": sku,
                        "received_quantity": str(qty),
                        "accepted_quantity": str(qty),
                        "rejected_quantity": "0",
                        "damaged_quantity": "0",
                    },
                ).status
                == "processed"
            )

        # 4: Duplicate receipt delivery cannot allocate twice
        dup = _ingest(
            db,
            env["org_id"],
            env["conn_id"],
            "goods_receipt_lines",
            "goods_receipt_line",
            "GRL-ALLOC-1",
            "grl-alloc-1-dup",
            {
                "goods_receipt_ext_id": "GR-ALLOC-1",
                "sku": env["pol1_sku"],
                "received_quantity": str(env["pol1_qty"]),
                "accepted_quantity": str(env["pol1_qty"]),
                "rejected_quantity": "0",
                "damaged_quantity": "0",
            },
        )
        assert dup.status in ("processed", "loop_prevented")

        # Verify total reserved for Order 1 Line 1 is exactly 10 (2 initial + 8 allocated), available_qty == 0
        all_res1 = db.execute(
            select(Reservation).where(
                Reservation.sales_order_id == env["order_id"],
                Reservation.sales_order_line_id == sol1.id,
                Reservation.status == "confirmed",
            )
        ).scalars().all()
        assert sum((r.quantity for r in all_res1), Decimal("0")) == Decimal("10.0000")

        bal1 = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == env["org_id"],
                InventoryBalance.product_id == sol1.product_id,
            )
        ).scalar_one()
        assert bal1.on_hand_qty == Decimal("10.0000")
        assert bal1.reserved_qty == Decimal("10.0000")
        assert bal1.available_qty == Decimal("0.0000")

        # 8: PO received -> SalesOrder is truthfully 'inventory_reserved', NOT 'fulfilled'
        so1 = db.get(SalesOrder, env["order_id"])
        assert so1 is not None and so1.status == "inventory_reserved"
        assert db.get(WorkflowExecution, env["wf_id"]).status == "completed"

    # 5: Competing Order 2 cannot steal Order 1's newly received stock
    order2 = client.post(
        "/api/v1/canonical/sales-orders",
        headers=env["headers"],
        json={
            "order_number": "SO-COMPETE-2",
            "lines": [{"product_id": str(sol1.product_id), "sku": env["pol1_sku"], "quantity": 5, "unit_price": 10}],
        },
    ).json()
    wf2 = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=env["headers"],
        json={
            "sales_order_id": order2["id"],
            "inventory_connection_id": str(env["conn_id"]),
            "procurement_connection_id": str(env["conn_id"]),
        },
    )
    assert wf2.status_code == 201, wf2.text
    assert wf2.json()["context_payload"]["reserved_qty"] == 0.0
    assert wf2.json()["context_payload"]["shortage_qty"] == 5.0


def test_6_8_insufficient_accepted_qty_leaves_order_pending_not_inventory_reserved(
    client: TestClient, test_provider_url: str
) -> None:
    """PO receives all 8 ordered units of Line 1, but 3 are rejected -> only 5 accepted.
    PO stays partially_received, SalesOrder stays partially_procured (NOT inventory_reserved or fulfilled).
    """
    env = _setup_full_o2p_for_receipts(
        client, test_provider_url, q1_order=10, q1_stock=2, q2_order=8, q2_stock=3
    )
    sf = get_session_factory()
    with sf() as db:
        assert (
            _ingest(
                db,
                env["org_id"],
                env["conn_id"],
                "goods_receipts",
                "goods_receipt",
                "GR-INSUFF",
                "gr-insuff",
                {
                    "receipt_number": "GR-INSUFF-001",
                    "po_number": env["po_number"],
                    "location_code": env["loc_code"],
                    "status": "received",
                },
            ).status
            == "processed"
        )
        assert (
            _ingest(
                db,
                env["org_id"],
                env["conn_id"],
                "goods_receipt_lines",
                "goods_receipt_line",
                "GRL-INSUFF-1",
                "grl-insuff-1",
                {
                    "goods_receipt_ext_id": "GR-INSUFF",
                    "sku": env["pol1_sku"],
                    "received_quantity": "8",
                    "accepted_quantity": "5",
                    "rejected_quantity": "3",
                    "damaged_quantity": "0",
                },
            ).status
            == "processed"
        )
        assert (
            _ingest(
                db,
                env["org_id"],
                env["conn_id"],
                "goods_receipt_lines",
                "goods_receipt_line",
                "GRL-INSUFF-2",
                "grl-insuff-2",
                {
                    "goods_receipt_ext_id": "GR-INSUFF",
                    "sku": env["pol2_sku"],
                    "received_quantity": "5",
                    "accepted_quantity": "5",
                    "rejected_quantity": "0",
                    "damaged_quantity": "0",
                },
            ).status
            == "processed"
        )

        db.expire_all()
        assert db.get(PurchaseOrderReference, env["po_id"]).status == "partially_received"
        assert db.get(SalesOrder, env["order_id"]).status == "partially_procured"
        assert db.get(WorkflowExecution, env["wf_id"]).status == "partially_received"


def test_7_12_unlinked_po_receipt_does_not_allocate_arbitrarily_and_tenant_isolated(
    client: TestClient, test_provider_url: str
) -> None:
    """7 & 12: Standalone PO (purchase_request_id=None) with an unrelated SalesOrder for the same SKU
    must NOT allocate received stock arbitrarily by SKU. Stock remains in available_qty.
    """
    tenant = register_tenant(client, org_name=f"Unlinked Corp {uuid.uuid4().hex[:6]}")
    org_id = uuid.UUID(tenant["active_organization"]["id"])
    headers = auth_headers(tenant["access_token"], str(org_id))

    m = client.post("/api/v1/connectors", headers=headers, json=_sample_test_provider_manifest("1.0.0")).json()
    conn = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": m["id"],
            "name": "Standalone IMS",
            "auth_method": "api_key",
            "base_url": test_provider_url,
        },
    ).json()
    conn_id = uuid.UUID(conn["id"])

    sf = get_session_factory()
    with sf() as db:
        for ext_res, cet in (("goods_receipts", "goods_receipt"), ("goods_receipt_lines", "goods_receipt_line")):
            ensure_test_field_mapping(
                db, organization_id=org_id, connection_id=conn_id, external_resource=ext_res, canonical_entity_type=cet
            )
        loc = InventoryLocation(organization_id=org_id, code="WH-UNL", name="Unlinked WH")
        prod = Product(organization_id=org_id, sku="SKU-UNL-1", name="Unlinked Prod", uom="ea")
        db.add_all([loc, prod])
        db.flush()
        bal = InventoryBalance(
            organization_id=org_id,
            product_id=prod.id,
            location_id=loc.id,
            on_hand_qty=Decimal("0"),
            reserved_qty=Decimal("0"),
            available_qty=Decimal("0"),
            uom="ea",
        )
        # Unrelated sales order with the same SKU
        so = SalesOrder(organization_id=org_id, order_number="SO-UNREL-1", status="confirmed")
        db.add_all([bal, so])
        db.flush()
        db.add(
            SalesOrderLine(
                organization_id=org_id,
                sales_order_id=so.id,
                line_number=1,
                product_id=prod.id,
                sku=prod.sku,
                quantity=Decimal("10"),
                unit_price=Decimal("5"),
            )
        )
        # Standalone PO (purchase_request_id=None)
        po = PurchaseOrderReference(
            organization_id=org_id,
            purchase_request_id=None,
            po_number="PO-UNL-1",
            status="submitted",
        )
        db.add(po)
        db.flush()
        db.add(
            PurchaseOrderLine(
                organization_id=org_id,
                purchase_order_id=po.id,
                product_id=prod.id,
                sku=prod.sku,
                quantity=Decimal("10"),
                uom="ea",
                unit_price=Decimal("5"),
                line_total=Decimal("50"),
            )
        )
        db.commit()

        assert (
            _ingest(
                db,
                org_id,
                conn_id,
                "goods_receipts",
                "goods_receipt",
                "GR-UNL",
                "gr-unl",
                {"receipt_number": "GR-UNL-001", "po_number": "PO-UNL-1", "location_code": "WH-UNL", "status": "received"},
            ).status
            == "processed"
        )
        assert (
            _ingest(
                db,
                org_id,
                conn_id,
                "goods_receipt_lines",
                "goods_receipt_line",
                "GRL-UNL-1",
                "grl-unl-1",
                {
                    "goods_receipt_ext_id": "GR-UNL",
                    "sku": "SKU-UNL-1",
                    "received_quantity": "10",
                    "accepted_quantity": "10",
                    "rejected_quantity": "0",
                    "damaged_quantity": "0",
                },
            ).status
            == "processed"
        )

        db.expire_all()
        bal_after = db.execute(
            select(InventoryBalance).where(InventoryBalance.organization_id == org_id)
        ).scalar_one()
        assert bal_after.on_hand_qty == Decimal("10.0000")
        assert bal_after.reserved_qty == Decimal("0.0000")
        assert bal_after.available_qty == Decimal("10.0000")
        assert db.execute(select(Reservation).where(Reservation.organization_id == org_id)).scalars().all() == []
        assert db.get(SalesOrder, so.id).status == "confirmed"


def test_9_10_barrier_synchronized_concurrent_receipt_and_reconcile_no_deadlock(
    client: TestClient, test_provider_url: str
) -> None:
    """9 & 10: Deliberate Barrier(3) interleaving between Line 1 receipt, Line 2 receipt,
    and standalone reconcile_procurement_lifecycle() on the exact same PO. Must never deadlock.
    """
    env = _setup_full_o2p_for_receipts(
        client, test_provider_url, q1_order=10, q1_stock=2, q2_order=8, q2_stock=3
    )
    sf = get_session_factory()
    with sf() as db:
        assert (
            _ingest(
                db,
                env["org_id"],
                env["conn_id"],
                "goods_receipts",
                "goods_receipt",
                "GR-BARR",
                "gr-barr",
                {
                    "receipt_number": "GR-BARR-001",
                    "po_number": env["po_number"],
                    "location_code": env["loc_code"],
                    "status": "received",
                },
            ).status
            == "processed"
        )
        ev1, _ = enqueue_sync_event(
            db,
            organization_id=env["org_id"],
            connection_id=env["conn_id"],
            sync_run_id=None,
            source_mode="manual",
            external_resource="goods_receipt_lines",
            canonical_entity_type="goods_receipt_line",
            external_record_id="GRL-BARR-1",
            dedup_key="grl-barr-1",
            payload={
                "goods_receipt_ext_id": "GR-BARR",
                "sku": env["pol1_sku"],
                "received_quantity": str(env["pol1_qty"]),
                "accepted_quantity": str(env["pol1_qty"]),
                "rejected_quantity": "0",
                "damaged_quantity": "0",
            },
        )
        ev2, _ = enqueue_sync_event(
            db,
            organization_id=env["org_id"],
            connection_id=env["conn_id"],
            sync_run_id=None,
            source_mode="manual",
            external_resource="goods_receipt_lines",
            canonical_entity_type="goods_receipt_line",
            external_record_id="GRL-BARR-2",
            dedup_key="grl-barr-2",
            payload={
                "goods_receipt_ext_id": "GR-BARR",
                "sku": env["pol2_sku"],
                "received_quantity": str(env["pol2_qty"]),
                "accepted_quantity": str(env["pol2_qty"]),
                "rejected_quantity": "0",
                "damaged_quantity": "0",
            },
        )
        db.commit()
        eid1, eid2 = ev1.id, ev2.id

    barrier = threading.Barrier(3, timeout=10.0)

    def _run_line1() -> str:
        barrier.wait()
        with sf() as db:
            return process_sync_event(db, organization_id=env["org_id"], sync_event_id=eid1).status

    def _run_line2() -> str:
        barrier.wait()
        with sf() as db:
            return process_sync_event(db, organization_id=env["org_id"], sync_event_id=eid2).status

    def _run_reconcile() -> str:
        barrier.wait()
        with sf() as db:
            res = reconcile_procurement_lifecycle(db, env["org_id"], env["po_id"])
            db.commit()
            return str(res.get("po_status"))

    with ThreadPoolExecutor(max_workers=3) as pool:
        f1 = pool.submit(_run_line1)
        f2 = pool.submit(_run_line2)
        f3 = pool.submit(_run_reconcile)
        r1, r2, r3 = f1.result(timeout=15), f2.result(timeout=15), f3.result(timeout=15)

    assert r1 == "processed"
    assert r2 == "processed"
    assert r3 in ("submitted", "partially_received", "received")

    with sf() as db:
        assert db.get(PurchaseOrderReference, env["po_id"]).status == "received"
        assert db.get(SalesOrder, env["order_id"]).status == "inventory_reserved"
        assert db.get(WorkflowExecution, env["wf_id"]).status == "completed"
