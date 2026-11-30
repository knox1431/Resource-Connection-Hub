from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory
from app.core.errors import RCHError
from app.core.security import TenantContext
from app.modules.canonical_model.models import (
    InventoryBalance,
    PurchaseOrderLine,
    PurchaseOrderReference,
    PurchaseRequest,
    PurchaseRequestLine,
    Reservation,
    SalesOrderLine,
    StockMovement,
)
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.workflow_engine.schemas import StartOrderToProcurementRequest
from app.modules.workflow_engine.service import start_order_to_procurement
from tests.test_phase4d_inventory_integrity import _setup_inventory_tenant


def _add_product_and_balance(
    client: TestClient, headers: dict[str, str], loc_id: str, sku: str, on_hand: int, unit_cost: float = 20.0
) -> str:
    prod = client.post(
        "/api/v1/canonical/products",
        headers=headers,
        json={"sku": sku, "name": f"Product {sku}", "unit_cost": unit_cost},
    ).json()
    assert (
        client.put(
            "/api/v1/canonical/inventory-balances",
            headers=headers,
            json={"product_id": prod["id"], "location_id": loc_id, "on_hand_qty": on_hand, "reserved_qty": 0},
        ).status_code
        == 200
    )
    return prod["id"]


def test_1_2_3_8_9_10_11_18_multiline_reservation_aggregation_and_idempotency(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, p1_id, loc_id, sku1 = _setup_inventory_tenant(client, test_provider_url, on_hand=10)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    p2_id = _add_product_and_balance(client, headers, loc_id, "SKU-ML-2", on_hand=5, unit_cost=30.0)
    p3_id = _add_product_and_balance(client, headers, loc_id, "SKU-ML-3", on_hand=2, unit_cost=40.0)
    vendor = client.post("/api/v1/canonical/vendors", headers=headers, json={"vendor_code": "V-ML", "name": "ML Vendor"}).json()

    # 1, 2, 3: 3-product order where SKU1 appears on TWO lines (4 + 4 = 8 <= 10), SKU2=5 (full), SKU3=6 (2 reserved, 4 shortage)
    order = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={
            "order_number": "SO-ML3-1",
            "lines": [
                {"product_id": p1_id, "sku": sku1, "quantity": 4, "unit_price": 10},
                {"product_id": p1_id, "sku": sku1, "quantity": 4, "unit_price": 10},
                {"product_id": p2_id, "sku": "SKU-ML-2", "quantity": 5, "unit_price": 30},
                {"product_id": p3_id, "sku": "SKU-ML-3", "quantity": 6, "unit_price": 40},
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
            "location_id": loc_id,
            "vendor_id": vendor["id"],
            "idempotency_key": "ml-idem-1",
        },
    )
    assert started.status_code == 201, started.text
    wf = started.json()
    assert wf["status"] == "awaiting_approval"
    assert wf["context_payload"]["reserved_qty"] == 15.0  # 4 + 4 + 5 + 2
    assert wf["context_payload"]["shortage_qty"] == 4.0   # 6 - 2 on SKU3
    assert len(wf["context_payload"]["line_reservations"]) == 4

    # 10. Duplicate retry with same idempotency_key returns existing execution without double-reserving
    retry = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={
            "sales_order_id": order["id"],
            "inventory_connection_id": conn_id,
            "procurement_connection_id": conn_id,
            "location_id": loc_id,
            "vendor_id": vendor["id"],
            "idempotency_key": "ml-idem-1",
        },
    )
    assert retry.status_code == 201
    assert retry.json()["id"] == wf["id"]

    # 11. Different idempotency_key on same active order -> 409
    diff = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={
            "sales_order_id": order["id"],
            "inventory_connection_id": conn_id,
            "procurement_connection_id": conn_id,
            "location_id": loc_id,
            "vendor_id": vendor["id"],
            "idempotency_key": "ml-idem-OTHER",
        },
    )
    assert diff.status_code == 409

    # 8 & 9: Reservation & StockMovement records match actual reservations
    session_factory = get_session_factory()
    with session_factory() as db:
        res_rows = db.execute(select(Reservation).where(Reservation.workflow_execution_id == uuid.UUID(wf["id"]))).scalars().all()
        assert len(res_rows) == 4
        assert all(r.sales_order_line_id is not None and r.status == "confirmed" for r in res_rows)

        movs = db.execute(
            select(StockMovement).where(
                StockMovement.organization_id == org_id,
                StockMovement.movement_type == "reservation",
            )
        ).scalars().all()
        assert len(movs) == 4
        assert sum((abs(m.quantity_delta) for m in movs), Decimal("0")) == Decimal("15.0000")


def test_4_5_17_invalid_or_unknown_line_rejects_before_any_hold(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, p1_id, loc_id, sku1 = _setup_inventory_tenant(client, test_provider_url, on_hand=10)
    vendor = client.post("/api/v1/canonical/vendors", headers=headers, json={"vendor_code": "V-INV", "name": "V"}).json()

    # Line 1 is valid (SKU1), Line 2 has unknown SKU -> entire workflow rejected before ANY hold on SKU1!
    order = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={
            "order_number": "SO-INV-L2",
            "lines": [
                {"product_id": p1_id, "sku": sku1, "quantity": 5, "unit_price": 10},
                {"sku": "UNKNOWN-LINE-2", "quantity": 2, "unit_price": 10},
            ],
        },
    ).json()

    resp = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={
            "sales_order_id": order["id"],
            "inventory_connection_id": conn_id,
            "procurement_connection_id": conn_id,
            "location_id": loc_id,
            "vendor_id": vendor["id"],
        },
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "product_not_found"

    # SKU1 inventory untouched (still 10 available, 0 reserved)
    bals = client.get("/api/v1/canonical/inventory-balances", headers=headers).json()
    assert Decimal(str(bals[0]["reserved_qty"])) == Decimal("0")
    assert Decimal(str(bals[0]["available_qty"])) == Decimal("10.0000")


def test_6_7_overlapping_multiline_orders_concurrent_no_oversell_no_deadlock(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, p1_id, loc_id, sku1 = _setup_inventory_tenant(client, test_provider_url, on_hand=10)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    p2_id = _add_product_and_balance(client, headers, loc_id, "SKU-OV-2", on_hand=10)
    vendor = client.post("/api/v1/canonical/vendors", headers=headers, json={"vendor_code": "V-OV", "name": "V"}).json()

    # Order A requests (P1=7, P2=7); Order B requests (P2=7, P1=7) -> opposite line order, sorted locking prevents deadlock!
    oA = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={
            "order_number": "SO-OV-A",
            "lines": [
                {"product_id": p1_id, "sku": sku1, "quantity": 7, "unit_price": 10},
                {"product_id": p2_id, "sku": "SKU-OV-2", "quantity": 7, "unit_price": 10},
            ],
        },
    ).json()
    oB = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={
            "order_number": "SO-OV-B",
            "lines": [
                {"product_id": p2_id, "sku": "SKU-OV-2", "quantity": 7, "unit_price": 10},
                {"product_id": p1_id, "sku": sku1, "quantity": 7, "unit_price": 10},
            ],
        },
    ).json()

    session_factory = get_session_factory()

    def _run(oid: str) -> float:
        with session_factory() as db:
            ctx = TenantContext(
                organization_id=org_id, user_id=None, role="owner", email="o@example.com", correlation_id=f"c-{oid[:6]}"
            )
            res = start_order_to_procurement(
                db,
                ctx,
                StartOrderToProcurementRequest(
                    sales_order_id=uuid.UUID(oid),
                    inventory_connection_id=uuid.UUID(conn_id),
                    procurement_connection_id=uuid.UUID(conn_id),
                    location_id=uuid.UUID(loc_id),
                    vendor_id=uuid.UUID(vendor["id"]),
                    idempotency_key=f"ov:{oid}",
                ),
            )
            return float(res.context_payload["reserved_qty"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        totals = list(pool.map(_run, [oA["id"], oB["id"]]))

    # Total reserved across P1 (10) + P2 (10) cannot exceed 20.0!
    assert sum(totals) == 20.0, totals
    with session_factory() as db:
        for pid in (p1_id, p2_id):
            bal = db.execute(
                select(InventoryBalance).where(
                    InventoryBalance.organization_id == org_id,
                    InventoryBalance.product_id == uuid.UUID(pid),
                    InventoryBalance.location_id == uuid.UUID(loc_id),
                )
            ).scalar_one()
            assert bal.reserved_qty == Decimal("10.0000")
            assert bal.available_qty == Decimal("0.0000")


def test_12_external_partial_success_failure_and_uncertain_outcomes(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, p1_id, loc_id, sku1 = _setup_inventory_tenant(client, test_provider_url, on_hand=10)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    p2_id = _add_product_and_balance(client, headers, loc_id, "SKU-PART-2", on_hand=10)
    vendor = client.post("/api/v1/canonical/vendors", headers=headers, json={"vendor_code": "V-PART", "name": "V"}).json()

    order = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={
            "order_number": "SO-PART-1",
            "lines": [
                {"product_id": p1_id, "sku": sku1, "quantity": 4, "unit_price": 10},
                {"product_id": p2_id, "sku": "SKU-PART-2", "quantity": 4, "unit_price": 10},
            ],
        },
    ).json()

    # Line 1 succeeds, Line 2 returns 504 uncertain_outcome!
    from app.modules.integration_engine.service import execute_connection_request as real_exec
    call_idx = 0

    def _exec_partial(db, ctx, cid, payload, **kwargs):
        nonlocal call_idx
        call_idx += 1
        if call_idx == 2:
            raise RCHError(
                status_code=504,
                error_category="timeout",
                code="upstream_timeout",
                message="Timeout on line 2",
                details={"upstream_status": 504},
            )
        return real_exec(db, ctx, cid, payload, **kwargs)

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_exec_partial):
        r = client.post(
            "/api/v1/workflows/order-to-procurement",
            headers=headers,
            json={
                "sales_order_id": order["id"],
                "inventory_connection_id": conn_id,
                "procurement_connection_id": conn_id,
                "location_id": loc_id,
                "vendor_id": vendor["id"],
            },
        )
    assert r.status_code == 201
    wf = r.json()
    assert wf["status"] == "uncertain_outcome"
    lr = wf["context_payload"]["line_reservations"]
    assert lr[0]["status"] == "confirmed"
    assert lr[1]["status"] == "uncertain"

    # Both local holds preserved for Phase 4G.2D / reconciliation
    session_factory = get_session_factory()
    with session_factory() as db:
        for pid in (p1_id, p2_id):
            bal = db.execute(
                select(InventoryBalance).where(
                    InventoryBalance.organization_id == org_id, InventoryBalance.product_id == uuid.UUID(pid)
                )
            ).scalar_one()
            assert bal.reserved_qty == Decimal("4.0000")


def test_13_14_15_multiline_pr_po_lines_and_unsupported_capability(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, p1_id, loc_id, sku1 = _setup_inventory_tenant(client, test_provider_url, on_hand=2)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    p2_id = _add_product_and_balance(client, headers, loc_id, "SKU-PR-2", on_hand=1, unit_cost=50.0)
    vendor = client.post("/api/v1/canonical/vendors", headers=headers, json={"vendor_code": "V-PR", "name": "V"}).json()

    # Both lines have shortages (SKU1: need 5, avail 2 -> short 3; SKU2: need 4, avail 1 -> short 3)
    order = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={
            "order_number": "SO-PR-ML",
            "lines": [
                {"product_id": p1_id, "sku": sku1, "quantity": 5, "unit_price": 50},
                {"product_id": p2_id, "sku": "SKU-PR-2", "quantity": 4, "unit_price": 50},
            ],
        },
    ).json()

    wf = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={
            "sales_order_id": order["id"],
            "inventory_connection_id": conn_id,
            "procurement_connection_id": conn_id,
            "location_id": loc_id,
            "vendor_id": vendor["id"],
        },
    ).json()
    assert wf["status"] == "awaiting_approval"

    session_factory = get_session_factory()
    with session_factory() as db:
        pr = db.get(PurchaseRequest, uuid.UUID(wf["context_payload"]["purchase_request_id"]))
        assert pr is not None
        pr_lines = db.execute(select(PurchaseRequestLine).where(PurchaseRequestLine.purchase_request_id == pr.id)).scalars().all()
        assert len(pr_lines) == 2
        assert {ln.sku: ln.quantity for ln in pr_lines} == {sku1: Decimal("3.0000"), "SKU-PR-2": Decimal("3.0000")}

    # Approve -> creates PurchaseOrderReference + 2 PurchaseOrderLine rows
    app_resp = client.post(
        f"/api/v1/workflows/executions/{wf['id']}/approve",
        headers=headers,
        json={"decision": "approve", "notes": "Approved multi-line PO"},
    )
    assert app_resp.status_code == 200, app_resp.text
    assert app_resp.json()["status"] == "awaiting_receipt"

    with session_factory() as db:
        po = db.execute(select(PurchaseOrderReference).where(PurchaseOrderReference.organization_id == org_id)).scalar_one()
        po_lines = db.execute(select(PurchaseOrderLine).where(PurchaseOrderLine.purchase_order_id == po.id)).scalars().all()
        assert len(po_lines) == 2
        assert {ln.sku: ln.quantity for ln in po_lines} == {sku1: Decimal("3.0000"), "SKU-PR-2": Decimal("3.0000")}

    # 15. Provider lacking multi-line PO capability (purchase_orders.multi_line = False) fails closed
    order2 = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={
            "order_number": "SO-PR-ML-UNSUP",
            "lines": [
                {"product_id": p1_id, "sku": sku1, "quantity": 2, "unit_price": 50},
                {"product_id": p2_id, "sku": "SKU-PR-2", "quantity": 2, "unit_price": 50},
            ],
        },
    ).json()
    wf2 = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={
            "sales_order_id": order2["id"],
            "inventory_connection_id": conn_id,
            "procurement_connection_id": conn_id,
            "location_id": loc_id,
            "vendor_id": vendor["id"],
        },
    ).json()
    with session_factory() as db:
        conn = db.get(IntegrationConnection, uuid.UUID(conn_id))
        assert conn is not None
        manifest = db.get(ConnectorManifest, conn.connector_manifest_id)
        assert manifest is not None
        caps = dict(manifest.read_write_capabilities or {})
        caps["purchase_orders"] = {"write": True, "multi_line": False}
        manifest.read_write_capabilities = caps
        db.commit()

    app2 = client.post(
        f"/api/v1/workflows/executions/{wf2['id']}/approve",
        headers=headers,
        json={"decision": "approve"},
    )
    assert app2.status_code == 200
    assert app2.json()["status"] == "failed"
    assert app2.json()["steps"][4]["error_category"] == "unsupported_capability"
