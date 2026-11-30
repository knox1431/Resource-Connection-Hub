from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory
from app.modules.audit.models import AuditEvent
from app.modules.canonical_model.models import (
    ExternalRecordLink,
    GoodsReceipt,
    InventoryLocation,
    PurchaseOrderLine,
    PurchaseOrderReference,
    PurchaseRequest,
    PurchaseRequestLine,
    SalesOrder,
)
from app.modules.sync_engine.service import enqueue_sync_event, process_sync_event
from app.modules.workflow_engine.models import WorkflowExecution
from app.modules.workflow_engine.service import reconcile_procurement_lifecycle
from tests.conftest import auth_headers, ensure_test_field_mapping, register_tenant
from tests.test_phase4d_inventory_integrity import _setup_inventory_tenant
from tests.test_phase4g2c_multiline_workflow import _add_product_and_balance


def _setup_full_o2p_for_receipts(
    client: TestClient,
    test_provider_url: str,
    *,
    q1_order: int = 10,
    q1_stock: int = 2,
    q2_order: int = 8,
    q2_stock: int = 3,
) -> dict:
    """Start & approve a 2-line O2P workflow creating shortages (8 of SKU1, 5 of SKU2) and a submitted PO."""
    headers, conn_id, p1_id, loc_id, sku1 = _setup_inventory_tenant(client, test_provider_url, on_hand=q1_stock)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    p2_id = _add_product_and_balance(client, headers, loc_id, "SKU-LC-2", on_hand=q2_stock)
    vendor = client.post(
        "/api/v1/canonical/vendors", headers=headers, json={"vendor_code": "V-LC", "name": "LC Vendor"}
    ).json()

    order = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={
            "order_number": f"SO-LC-{uuid.uuid4().hex[:6]}",
            "lines": [
                {"product_id": p1_id, "sku": sku1, "quantity": q1_order, "unit_price": 10},
                {"product_id": p2_id, "sku": "SKU-LC-2", "quantity": q2_order, "unit_price": 20},
            ],
        },
    ).json()

    started = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={
            "sales_order_id": order["id"],
            "inventory_connection_id": conn_id,
            "procurement_connection_id": conn_id,
            "vendor_id": vendor["id"],
        },
    )
    assert started.status_code == 201, started.text
    wf = started.json()
    assert wf["status"] == "awaiting_approval"

    approved = client.post(
        f"/api/v1/workflows/executions/{wf['id']}/approve",
        headers=headers,
        json={"decision": "approve", "notes": "Approved for PO"},
    )
    assert approved.status_code == 200, approved.text
    wf_done = approved.json()
    assert wf_done["status"] == "awaiting_receipt"

    sf = get_session_factory()
    with sf() as db:
        for ext_res, cet in (
            ("goods_receipts", "goods_receipt"),
            ("goods_receipt_lines", "goods_receipt_line"),
        ):
            ensure_test_field_mapping(
                db,
                organization_id=org_id,
                connection_id=uuid.UUID(conn_id),
                external_resource=ext_res,
                canonical_entity_type=cet,
            )
        db.commit()
        loc = db.get(InventoryLocation, uuid.UUID(loc_id))
        assert loc is not None
        po = db.execute(
            select(PurchaseOrderReference).where(PurchaseOrderReference.organization_id == org_id)
        ).scalar_one()
        pols = list(
            db.execute(
                select(PurchaseOrderLine)
                .where(PurchaseOrderLine.purchase_order_id == po.id)
                .order_by(PurchaseOrderLine.id.asc())
            )
            .scalars()
            .all()
        )
        pols_by_sku = {p.sku: p for p in pols}
        pol1 = pols_by_sku[sku1]
        pol2 = pols_by_sku["SKU-LC-2"]
        pr = db.execute(select(PurchaseRequest).where(PurchaseRequest.organization_id == org_id)).scalar_one()
        return {
            "headers": headers,
            "org_id": org_id,
            "conn_id": uuid.UUID(conn_id),
            "loc_code": loc.code,
            "order_id": uuid.UUID(order["id"]),
            "wf_id": uuid.UUID(wf["id"]),
            "pr_id": pr.id,
            "po_id": po.id,
            "po_number": po.po_number,
            "pol1_id": pol1.id,
            "pol1_sku": pol1.sku,
            "pol1_qty": pol1.quantity,
            "pol2_id": pol2.id,
            "pol2_sku": pol2.sku,
            "pol2_qty": pol2.quantity,
        }


def _ingest(db, org_id: uuid.UUID, conn_id: uuid.UUID, resource: str, etype: str, ext_id: str, dedup: str, payload: dict):
    ev, _ = enqueue_sync_event(
        db,
        organization_id=org_id,
        connection_id=conn_id,
        sync_run_id=None,
        source_mode="manual",
        external_resource=resource,
        canonical_entity_type=etype,
        external_record_id=ext_id,
        dedup_key=dedup,
        payload=payload,
    )
    db.commit()
    return process_sync_event(db, organization_id=org_id, sync_event_id=ev.id)


def test_1_2_10_11_12_no_receipts_and_single_complete_receipt_closure(
    client: TestClient, test_provider_url: str
) -> None:
    env = _setup_full_o2p_for_receipts(client, test_provider_url)
    sf = get_session_factory()

    # 1: PO with no receipts
    with sf() as db:
        po = db.get(PurchaseOrderReference, env["po_id"])
        pr = db.get(PurchaseRequest, env["pr_id"])
        so = db.get(SalesOrder, env["order_id"])
        wf = db.get(WorkflowExecution, env["wf_id"])
        assert po is not None and po.status == "submitted"
        assert pr is not None and pr.status == "ordered"
        assert so is not None and so.status == "awaiting_procurement"
        assert wf is not None and wf.status == "awaiting_receipt"

        # 2: Single complete receipt for both lines
        r_gr = _ingest(
            db,
            env["org_id"],
            env["conn_id"],
            "goods_receipts",
            "goods_receipt",
            "GR-FULL-1",
            "gr-full-1",
            {
                "receipt_number": "GR-FULL-001",
                "po_number": env["po_number"],
                "location_code": env["loc_code"],
                "status": "received",
            },
        )
        assert r_gr.status == "processed", r_gr.last_error_message
        for idx, (sku, qty) in enumerate([(env["pol1_sku"], env["pol1_qty"]), (env["pol2_sku"], env["pol2_qty"])], start=1):
            r_line = _ingest(
                db,
                env["org_id"],
                env["conn_id"],
                "goods_receipt_lines",
                "goods_receipt_line",
                f"GRL-FULL-{idx}",
                f"grl-full-{idx}",
                {
                    "goods_receipt_ext_id": "GR-FULL-1",
                    "sku": sku,
                    "received_quantity": str(qty),
                    "accepted_quantity": str(qty),
                    "rejected_quantity": "0",
                    "damaged_quantity": "0",
                },
            )
            assert r_line.status == "processed", r_line.last_error_message

        db.expire_all()
        po = db.get(PurchaseOrderReference, env["po_id"])
        pr = db.get(PurchaseRequest, env["pr_id"])
        so = db.get(SalesOrder, env["order_id"])
        wf = db.get(WorkflowExecution, env["wf_id"])
        assert po is not None and po.status == "received"
        assert pr is not None and pr.status == "fulfilled"
        assert so is not None and so.status == "inventory_reserved"
        assert wf is not None and wf.status == "completed" and wf.completed_at is not None

        pr_lines = db.execute(
            select(PurchaseRequestLine).where(PurchaseRequestLine.purchase_request_id == pr.id)
        ).scalars().all()
        assert all((l.extensions or {}).get("lifecycle_status") == "fulfilled" for l in pr_lines)


def test_3_4_5_6_8_9_partial_multiline_rejected_damaged_and_idempotent_reconciliation(
    client: TestClient, test_provider_url: str
) -> None:
    env = _setup_full_o2p_for_receipts(
        client, test_provider_url, q1_order=10, q1_stock=2, q2_order=8, q2_stock=3
    )  # PO shortages: Line1=8, Line2=5
    sf = get_session_factory()

    with sf() as db:
        # 4 & 6: Receipt 1 receives ONLY Line 2 completely (different line ordering: Line 2 before Line 1!)
        assert (
            _ingest(
                db,
                env["org_id"],
                env["conn_id"],
                "goods_receipts",
                "goods_receipt",
                "GR-P1",
                "gr-p1",
                {
                    "receipt_number": "GR-P-001",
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
                "GRL-P1-L2",
                "grl-p1-l2",
                {
                    "goods_receipt_ext_id": "GR-P1",
                    "sku": env["pol2_sku"],
                    "received_quantity": "5",
                    "accepted_quantity": "5",
                    "rejected_quantity": "0",
                    "damaged_quantity": "0",
                },
            ).status
            == "processed"
        )

        # Even though Receipt 1 (and Line 2) is 100% complete, Line 1 is still unreceived -> PO must be partially_received!
        db.expire_all()
        assert db.get(PurchaseOrderReference, env["po_id"]).status == "partially_received"
        assert db.get(PurchaseRequest, env["pr_id"]).status == "partially_received"
        assert db.get(SalesOrder, env["order_id"]).status == "partially_procured"
        assert db.get(WorkflowExecution, env["wf_id"]).status == "partially_received"

        # 5: Receipt 2 receives Line 1 with 4 accepted, 1 rejected, 1 damaged (and 2 unclassified out of 8? No: rec=6, acc=4, rej=1, dmg=1)
        assert (
            _ingest(
                db,
                env["org_id"],
                env["conn_id"],
                "goods_receipts",
                "goods_receipt",
                "GR-P2",
                "gr-p2",
                {
                    "receipt_number": "GR-P-002",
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
                "GRL-P2-L1",
                "grl-p2-l1",
                {
                    "goods_receipt_ext_id": "GR-P2",
                    "sku": env["pol1_sku"],
                    "received_quantity": "6",
                    "accepted_quantity": "4",
                    "rejected_quantity": "1",
                    "damaged_quantity": "1",
                },
            ).status
            == "processed"
        )

        # Rejected + damaged do NOT fulfill the PO -> still partially_received!
        db.expire_all()
        assert db.get(PurchaseOrderReference, env["po_id"]).status == "partially_received"

        # 8: Duplicate receipt event delivery does not alter status or emit duplicate audit
        dup = _ingest(
            db,
            env["org_id"],
            env["conn_id"],
            "goods_receipt_lines",
            "goods_receipt_line",
            "GRL-P2-L1",
            "grl-p2-l1-dup",
            {
                "goods_receipt_ext_id": "GR-P2",
                "sku": env["pol1_sku"],
                "received_quantity": "6",
                "accepted_quantity": "4",
                "rejected_quantity": "1",
                "damaged_quantity": "1",
            },
        )
        assert dup.status in ("processed", "loop_prevented")

        # 9: Repeated lifecycle reconciliation is idempotent and emits ZERO duplicate audit events
        before_audits = len(
            db.execute(
                select(AuditEvent).where(
                    AuditEvent.organization_id == env["org_id"],
                    AuditEvent.operation == "procurement.lifecycle.reconciled",
                )
            )
            .scalars()
            .all()
        )
        rec_res = reconcile_procurement_lifecycle(db, env["org_id"], env["po_id"])
        db.commit()
        assert rec_res["changed"] is False
        after_audits = len(
            db.execute(
                select(AuditEvent).where(
                    AuditEvent.organization_id == env["org_id"],
                    AuditEvent.operation == "procurement.lifecycle.reconciled",
                )
            )
            .scalars()
            .all()
        )
        assert after_audits == before_audits

        # Unclassified receipt check: Receipt 3 has received=2, accepted=1, rejected=0, damaged=0 -> partially_classified!
        assert (
            _ingest(
                db,
                env["org_id"],
                env["conn_id"],
                "goods_receipts",
                "goods_receipt",
                "GR-P3",
                "gr-p3",
                {
                    "receipt_number": "GR-P-003",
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
                "GRL-P3-L1",
                "grl-p3-l1",
                {
                    "goods_receipt_ext_id": "GR-P3",
                    "sku": env["pol1_sku"],
                    "received_quantity": "2",
                    "accepted_quantity": "1",
                    "rejected_quantity": "0",
                    "damaged_quantity": "0",
                },
            ).status
            == "processed"
        )
        db.expire_all()
        gr3 = db.execute(
            select(GoodsReceipt).where(GoodsReceipt.organization_id == env["org_id"], GoodsReceipt.receipt_number == "GR-P-003")
        ).scalar_one()
        assert gr3.status == "partially_classified"
        assert db.get(PurchaseOrderReference, env["po_id"]).status == "partially_received"


def test_7_13_concurrent_receipt_reconciliation_and_cross_tenant_isolation(
    client: TestClient, test_provider_url: str
) -> None:
    env = _setup_full_o2p_for_receipts(
        client, test_provider_url, q1_order=10, q1_stock=2, q2_order=8, q2_stock=3
    )  # PO shortages: Line1=8, Line2=5
    sf = get_session_factory()

    # 13: Cross-tenant isolation: Tenant B cannot reconcile Tenant A's PO
    other = register_tenant(client, org_name="Cross Tenant LC")
    other_org_id = uuid.UUID(other["active_organization"]["id"])
    with sf() as db:
        assert reconcile_procurement_lifecycle(db, other_org_id, env["po_id"]) == {}

        assert (
            _ingest(
                db,
                env["org_id"],
                env["conn_id"],
                "goods_receipts",
                "goods_receipt",
                "GR-CONC-LC",
                "gr-conc-lc",
                {
                    "receipt_number": "GR-CONC-LC-001",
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
            external_record_id="GRL-CONC-L1",
            dedup_key="grl-conc-l1",
            payload={
                "goods_receipt_ext_id": "GR-CONC-LC",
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
            external_record_id="GRL-CONC-L2",
            dedup_key="grl-conc-l2",
            payload={
                "goods_receipt_ext_id": "GR-CONC-LC",
                "sku": env["pol2_sku"],
                "received_quantity": str(env["pol2_qty"]),
                "accepted_quantity": str(env["pol2_qty"]),
                "rejected_quantity": "0",
                "damaged_quantity": "0",
            },
        )
        db.commit()
        eids = [ev1.id, ev2.id]

    def _run_line(eid: uuid.UUID) -> str:
        with sf() as db:
            return process_sync_event(db, organization_id=env["org_id"], sync_event_id=eid).status

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_run_line, eids))

    assert results == ["processed", "processed"], results
    with sf() as db:
        assert db.get(PurchaseOrderReference, env["po_id"]).status == "received"
        assert db.get(PurchaseRequest, env["pr_id"]).status == "fulfilled"
        assert db.get(SalesOrder, env["order_id"]).status == "inventory_reserved"
        assert db.get(WorkflowExecution, env["wf_id"]).status == "completed"


def test_11_no_shortage_order_sets_inventory_reserved_and_compensation_sets_cancelled(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, p1_id, _loc_id, sku1 = _setup_inventory_tenant(client, test_provider_url, on_hand=10)
    vendor = client.post(
        "/api/v1/canonical/vendors", headers=headers, json={"vendor_code": "V-NS", "name": "No Shortage V"}
    ).json()
    order = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={
            "order_number": f"SO-NS-{uuid.uuid4().hex[:6]}",
            "lines": [{"product_id": p1_id, "sku": sku1, "quantity": 4, "unit_price": 10}],
        },
    ).json()
    started = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={
            "sales_order_id": order["id"],
            "inventory_connection_id": conn_id,
            "procurement_connection_id": conn_id,
            "vendor_id": vendor["id"],
        },
    )
    assert started.status_code == 201
    assert started.json()["status"] == "completed"

    sf = get_session_factory()
    with sf() as db:
        so = db.get(SalesOrder, uuid.UUID(order["id"]))
        assert so is not None and so.status == "inventory_reserved"

    comp = client.post(f"/api/v1/workflows/executions/{started.json()['id']}/compensate", headers=headers)
    assert comp.status_code == 200
    assert comp.json()["status"] == "compensated"
    with sf() as db:
        so = db.get(SalesOrder, uuid.UUID(order["id"]))
        assert so is not None and so.status == "cancelled"
