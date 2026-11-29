from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.database import get_session_factory
from app.core.errors import RCHError
from app.core.security import TenantContext
from app.modules.canonical_model.models import Reservation, SalesOrder, SalesOrderLine
from app.modules.workflow_engine.schemas import StartOrderToProcurementRequest
from app.modules.workflow_engine.service import start_order_to_procurement
from tests.conftest import auth_headers, register_tenant
from tests.test_phase4d_inventory_integrity import _setup_inventory_tenant


def test_1_2_3_multiline_order_line_numbers_legacy_and_duplicate_rejection(
    client: TestClient, test_provider_url: str
) -> None:
    headers, _conn_id, prod1_id, _loc_id, sku1 = _setup_inventory_tenant(client, test_provider_url, on_hand=20)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    prod2 = client.post(
        "/api/v1/canonical/products",
        headers=headers,
        json={"sku": "SKU-4G-2", "name": "Prod 2", "uom": "BOX", "unit_cost": 15.0},
    ).json()

    # 1. Multi-line order auto-assigns sequential line_numbers and inherits product uom
    resp = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={
            "order_number": "SO-ML-1",
            "lines": [
                {"product_id": prod1_id, "sku": sku1, "quantity": 2, "unit_price": 10},
                {"product_id": prod2["id"], "sku": "SKU-4G-2", "uom": "BOX", "quantity": 3, "unit_price": 20},
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    lines = resp.json()["lines"]
    assert len(lines) == 2
    assert [ln["line_number"] for ln in lines] == [1, 2]
    assert lines[1]["uom"] == "BOX"

    # 3. Duplicate line_numbers rejected by API (422) and DB partial unique index (IntegrityError)
    dup_resp = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={
            "order_number": "SO-ML-DUP",
            "lines": [
                {"line_number": 1, "product_id": prod1_id, "sku": sku1, "quantity": 1, "unit_price": 0},
                {"line_number": 1, "product_id": prod2["id"], "sku": "SKU-4G-2", "quantity": 1, "unit_price": 0},
            ],
        },
    )
    assert dup_resp.status_code == 422
    assert dup_resp.json()["error"]["code"] == "duplicate_line_number"

    session_factory = get_session_factory()
    order_id = uuid.UUID(resp.json()["id"])
    with session_factory() as db:
        db.add(
            SalesOrderLine(
                organization_id=org_id,
                sales_order_id=order_id,
                line_number=1,
                product_id=uuid.UUID(prod1_id),
                sku=sku1,
                quantity=Decimal("1"),
                unit_price=Decimal("5"),
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    # 2. Legacy order with line_number=None remains readable & compatible
    with session_factory() as db:
        legacy_order = SalesOrder(
            organization_id=org_id,
            order_number="SO-LEGACY-NULL",
            status="confirmed",
            total_amount=Decimal("10"),
        )
        db.add(legacy_order)
        db.flush()
        db.add(
            SalesOrderLine(
                organization_id=org_id,
                sales_order_id=legacy_order.id,
                line_number=None,
                product_id=uuid.UUID(prod1_id),
                sku=sku1,
                quantity=Decimal("1"),
                unit_price=Decimal("10"),
            )
        )
        db.commit()

    listed = client.get("/api/v1/canonical/sales-orders", headers=headers).json()
    assert any(o["order_number"] == "SO-LEGACY-NULL" for o in listed)


def test_4_5_6_7_8_9_10_step0_validation_rejects_invalid_orders(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, prod_id, loc_id, sku = _setup_inventory_tenant(client, test_provider_url, on_hand=10)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    vendor = client.post("/api/v1/canonical/vendors", headers=headers, json={"vendor_code": "V-4G", "name": "V"}).json()
    session_factory = get_session_factory()

    # 5 & 6: API rejects quantity <= 0 and unit_price < 0
    assert (
        client.post(
            "/api/v1/canonical/sales-orders",
            headers=headers,
            json={"order_number": "SO-Q0", "lines": [{"product_id": prod_id, "sku": sku, "quantity": 0, "unit_price": 0}]},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/canonical/sales-orders",
            headers=headers,
            json={"order_number": "SO-PN", "lines": [{"product_id": prod_id, "sku": sku, "quantity": 1, "unit_price": -5}]},
        ).status_code
        == 422
    )

    # DB CheckConstraints reject quantity <= 0 and unit_price < 0
    order = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={"order_number": "SO-DB-CHK", "lines": [{"product_id": prod_id, "sku": sku, "quantity": 2, "unit_price": 5}]},
    ).json()
    with session_factory() as db:
        for qty, price in ((Decimal("0"), Decimal("5")), (Decimal("-1"), Decimal("5")), (Decimal("1"), Decimal("-1"))):
            db.add(
                SalesOrderLine(
                    organization_id=org_id,
                    sales_order_id=uuid.UUID(order["id"]),
                    line_number=99,
                    product_id=uuid.UUID(prod_id),
                    sku=sku,
                    quantity=qty,
                    unit_price=price,
                )
            )
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()

    # 4. Zero-line order rejected by Step 0
    with session_factory() as db:
        empty_order = SalesOrder(organization_id=org_id, order_number="SO-EMPTY", status="confirmed")
        db.add(empty_order)
        db.commit()
        empty_id = empty_order.id
    r_empty = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={"sales_order_id": str(empty_id), "inventory_connection_id": conn_id, "procurement_connection_id": conn_id, "location_id": loc_id, "vendor_id": vendor["id"]},
    )
    assert r_empty.status_code == 422
    assert r_empty.json()["error"]["code"] == "empty_sales_order"

    # 7. Unknown product rejected by Step 0
    unk_order = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={"order_number": "SO-UNK-PROD", "lines": [{"sku": "NO-SUCH-SKU", "quantity": 1, "unit_price": 0}]},
    ).json()
    r_unk = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={"sales_order_id": unk_order["id"], "inventory_connection_id": conn_id, "procurement_connection_id": conn_id, "location_id": loc_id, "vendor_id": vendor["id"]},
    )
    assert r_unk.status_code == 422
    assert r_unk.json()["error"]["code"] == "product_not_found"

    # 8. Cross-tenant product reference rejected on create_sales_order (404)
    other_headers, _oc, other_prod, _ol, other_sku = _setup_inventory_tenant(
        client, test_provider_url, org_name="Other Org 4G"
    )
    assert (
        client.post(
            "/api/v1/canonical/sales-orders",
            headers=headers,
            json={"order_number": "SO-XT-PROD", "lines": [{"product_id": other_prod, "sku": other_sku, "quantity": 1, "unit_price": 0}]},
        ).status_code
        == 404
    )

    # 9. Invalid location rejected (404)
    assert (
        client.post(
            "/api/v1/workflows/order-to-procurement",
            headers=headers,
            json={"sales_order_id": order["id"], "inventory_connection_id": conn_id, "procurement_connection_id": conn_id, "location_id": str(uuid.uuid4()), "vendor_id": vendor["id"]},
        ).status_code
        == 404
    )

    # 10. Order in invalid status rejected (422 invalid_sales_order_status)
    cancelled = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={"order_number": "SO-CANC", "status": "cancelled", "lines": [{"product_id": prod_id, "sku": sku, "quantity": 1, "unit_price": 0}]},
    ).json()
    r_canc = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={"sales_order_id": cancelled["id"], "inventory_connection_id": conn_id, "procurement_connection_id": conn_id, "location_id": loc_id, "vendor_id": vendor["id"]},
    )
    assert r_canc.status_code == 422
    assert r_canc.json()["error"]["code"] == "invalid_sales_order_status"


def test_11_12_13_active_workflow_guard_concurrency_and_reservation_links(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, prod_id, loc_id, sku = _setup_inventory_tenant(client, test_provider_url, on_hand=10)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    vendor = client.post("/api/v1/canonical/vendors", headers=headers, json={"vendor_code": "V-ACT", "name": "V"}).json()
    order = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={"order_number": "SO-ACT-1", "lines": [{"product_id": prod_id, "sku": sku, "quantity": 15, "unit_price": 10}]},
    ).json()

    # 11. Concurrent workflow starts on the SAME order with DIFFERENT idempotency keys:
    # exactly 1 succeeds (awaiting_approval) and the other is rejected (409 order_workflow_already_active)!
    session_factory = get_session_factory()

    def _start(idx: int) -> str:
        with session_factory() as db:
            ctx = TenantContext(
                organization_id=org_id,
                user_id=None,
                role="owner",
                email="owner@example.com",
                correlation_id=f"corr-{uuid.uuid4().hex[:8]}",
            )
            try:
                res = start_order_to_procurement(
                    db,
                    ctx,
                    StartOrderToProcurementRequest(
                        sales_order_id=uuid.UUID(order["id"]),
                        inventory_connection_id=uuid.UUID(conn_id),
                        procurement_connection_id=uuid.UUID(conn_id),
                        location_id=uuid.UUID(loc_id),
                        vendor_id=uuid.UUID(vendor["id"]),
                        idempotency_key=f"diff-idem-{idx}",
                    ),
                )
                return f"ok:{res.id}:{res.status}"
            except RCHError as exc:
                return f"err:{exc.code}"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(_start, [1, 2]))

    ok_outcomes = [o for o in outcomes if o.startswith("ok:")]
    err_outcomes = [o for o in outcomes if o.startswith("err:")]
    assert len(ok_outcomes) == 1, outcomes
    assert err_outcomes == ["err:order_workflow_already_active"], outcomes

    # 13. Reservation links sales_order_line_id and workflow_execution_id
    exec_id = uuid.UUID(ok_outcomes[0].split(":")[1])
    with session_factory() as db:
        res = db.execute(
            select(Reservation).where(
                Reservation.organization_id == org_id,
                Reservation.sales_order_id == uuid.UUID(order["id"]),
            )
        ).scalar_one()
        assert res.sales_order_line_id is not None
        assert res.workflow_execution_id == exec_id


def test_phase4g2a1_unit_price_required_vs_explicit_zero(
    client: TestClient, test_provider_url: str
) -> None:
    headers, _conn_id, prod_id, _loc_id, sku = _setup_inventory_tenant(client, test_provider_url, on_hand=10)

    # 1. Missing unit_price (omitted or null) -> rejected (422)
    r_missing = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={"order_number": "SO-P-MISS", "lines": [{"product_id": prod_id, "sku": sku, "quantity": 1}]},
    )
    assert r_missing.status_code == 422

    r_null = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={"order_number": "SO-P-NULL", "lines": [{"product_id": prod_id, "sku": sku, "quantity": 1, "unit_price": None}]},
    )
    assert r_null.status_code == 422

    # 2. Negative unit_price -> rejected (422)
    r_neg = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={"order_number": "SO-P-NEG", "lines": [{"product_id": prod_id, "sku": sku, "quantity": 1, "unit_price": -0.01}]},
    )
    assert r_neg.status_code == 422

    # 3. Explicit unit_price = 0 -> accepted (201)
    r_zero = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={"order_number": "SO-P-ZERO", "lines": [{"product_id": prod_id, "sku": sku, "quantity": 2, "unit_price": 0}]},
    )
    assert r_zero.status_code == 201, r_zero.text
    assert Decimal(str(r_zero.json()["lines"][0]["unit_price"])) == Decimal("0")

    # 4. Explicit positive unit_price -> accepted (201)
    r_pos = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={"order_number": "SO-P-POS", "lines": [{"product_id": prod_id, "sku": sku, "quantity": 2, "unit_price": 12.5}]},
    )
    assert r_pos.status_code == 201, r_pos.text
    assert Decimal(str(r_pos.json()["total_amount"])) == Decimal("25.0000")
