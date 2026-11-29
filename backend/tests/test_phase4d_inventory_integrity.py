from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.database import get_session_factory
from app.core.security import TenantContext
from app.modules.canonical_model.models import (
    InventoryBalance,
    InventoryLocation,
    Product,
    Reservation,
    SalesOrder,
    SalesOrderLine,
    StockMovement,
)
from app.modules.sync_engine.models import SyncEvent
from app.modules.sync_engine.service import _upsert_canonical_from_mapped
from app.modules.workflow_engine.schemas import StartOrderToProcurementRequest
from app.modules.workflow_engine.service import start_order_to_procurement
from tests.conftest import auth_headers, register_tenant
from tests.test_module1_connector_registry import _sample_test_provider_manifest


def _setup_inventory_tenant(
    client: TestClient, test_provider_url: str, *, org_name: str = "Inv Corp", on_hand: int = 10
) -> tuple[dict[str, str], str, str, str, str]:
    tenant = register_tenant(client, org_name=org_name)
    org_id = tenant["active_organization"]["id"]
    headers = auth_headers(tenant["access_token"], org_id)

    m = client.post("/api/v1/connectors", headers=headers, json=_sample_test_provider_manifest("1.0.0")).json()
    conn = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": m["id"],
            "name": "Local Test IMS",
            "auth_method": "api_key",
            "base_url": test_provider_url,
        },
    ).json()
    conn_id = conn["id"]
    client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"api_key": "test-api-key-valid"},
    )
    defn = client.post(
        f"/api/v1/connections/{conn_id}/definitions",
        headers=headers,
        json={
            "base_url": test_provider_url,
            "resources": [
                {"name": "create_reservation", "method": "POST", "path": "/api/reservations"},
                {"name": "get_reservation", "method": "GET", "path": "/api/reservations/{ext_id}"},
                {"name": "delete_reservation", "method": "DELETE", "path": "/api/reservations/{ext_id}"},
                {"name": "create_purchase_order", "method": "POST", "path": "/api/purchase-orders"},
                {"name": "get_purchase_order", "method": "GET", "path": "/api/purchase-orders/{ext_id}"},
            ],
        },
    ).json()
    assert (
        client.post(f"/api/v1/connections/{conn_id}/definitions/{defn['id']}/activate", headers=headers).status_code
        == 200
    )

    prod = client.post(
        "/api/v1/canonical/products",
        headers=headers,
        json={"sku": f"VALVE-{uuid.uuid4().hex[:6]}", "name": "Control Valve", "unit_cost": 50.0},
    ).json()
    loc = client.post(
        "/api/v1/canonical/inventory-locations",
        headers=headers,
        json={"code": f"WH-{uuid.uuid4().hex[:6]}", "name": "Main Warehouse"},
    ).json()
    bal = client.put(
        "/api/v1/canonical/inventory-balances",
        headers=headers,
        json={
            "product_id": prod["id"],
            "location_id": loc["id"],
            "on_hand_qty": on_hand,
            "reserved_qty": 0,
            "available_qty": on_hand,
        },
    )
    assert bal.status_code == 200, bal.text
    return headers, conn_id, prod["id"], loc["id"], prod["sku"]


def test_1_2_3_negative_quantities_rejected_by_api_and_db_constraints(
    client: TestClient, test_provider_url: str
) -> None:
    headers, _conn_id, prod_id, loc_id, _sku = _setup_inventory_tenant(client, test_provider_url)
    org_id = uuid.UUID(headers["X-Organization-ID"])

    # 1, 2, 3: API schema / service validation rejects negative quantities
    for payload in (
        {"product_id": prod_id, "location_id": loc_id, "on_hand_qty": -1, "reserved_qty": 0, "available_qty": 0},
        {"product_id": prod_id, "location_id": loc_id, "on_hand_qty": 5, "reserved_qty": -1, "available_qty": 5},
        {"product_id": prod_id, "location_id": loc_id, "on_hand_qty": 5, "reserved_qty": 0, "available_qty": -1},
        {"product_id": prod_id, "location_id": loc_id, "on_hand_qty": 5, "reserved_qty": 8},
    ):
        resp = client.put("/api/v1/canonical/inventory-balances", headers=headers, json=payload)
        assert resp.status_code == 422, resp.text

    # Verify PostgreSQL CHECK constraints directly reject negative quantities
    session_factory = get_session_factory()
    for col in ("on_hand_qty", "reserved_qty", "available_qty"):
        with session_factory() as db:
            bal = db.execute(
                select(InventoryBalance).where(
                    InventoryBalance.organization_id == org_id,
                    InventoryBalance.product_id == uuid.UUID(prod_id),
                    InventoryBalance.location_id == uuid.UUID(loc_id),
                )
            ).scalar_one()
            setattr(bal, col, Decimal("-0.5"))
            with pytest.raises(IntegrityError):
                db.flush()
            db.rollback()


def test_4_concurrent_reservations_cannot_oversell_stock_real_postgres(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, prod_id, loc_id, sku = _setup_inventory_tenant(client, test_provider_url, on_hand=10)
    org_id = uuid.UUID(headers["X-Organization-ID"])

    vendor = client.post(
        "/api/v1/canonical/vendors",
        headers=headers,
        json={"vendor_code": "V-CONC", "name": "Concurrent Vendor"},
    ).json()

    # Two separate sales orders each requesting 8 units (total 16 > 10 available!)
    order1 = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={"order_number": "SO-CONC-1", "lines": [{"product_id": prod_id, "sku": sku, "quantity": 8, "unit_price": 0}]},
    ).json()
    order2 = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={"order_number": "SO-CONC-2", "lines": [{"product_id": prod_id, "sku": sku, "quantity": 8, "unit_price": 0}]},
    ).json()

    session_factory = get_session_factory()

    def _run_order(order_id: str) -> dict:
        with session_factory() as db:
            ctx = TenantContext(
                organization_id=org_id,
                user_id=None,
                role="owner",
                email="owner@example.com",
                correlation_id=f"corr-{uuid.uuid4().hex[:8]}",
            )
            res = start_order_to_procurement(
                db,
                ctx,
                StartOrderToProcurementRequest(
                    sales_order_id=uuid.UUID(order_id),
                    inventory_connection_id=uuid.UUID(conn_id),
                    procurement_connection_id=uuid.UUID(conn_id),
                    location_id=uuid.UUID(loc_id),
                    vendor_id=uuid.UUID(vendor["id"]),
                    idempotency_key=f"o2p-conc:{order_id}",
                ),
            )
            return res.model_dump(mode="json")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_run_order, [order1["id"], order2["id"]]))

    reserved_totals = sorted(r["context_payload"]["reserved_qty"] for r in results)
    # One order gets 8.0, the other can only get 2.0 (shortage 6.0) -> total reserved = 10.0, NEVER 16.0!
    assert reserved_totals == [2.0, 8.0], results

    with session_factory() as db:
        bal = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == org_id,
                InventoryBalance.product_id == uuid.UUID(prod_id),
                InventoryBalance.location_id == uuid.UUID(loc_id),
            )
        ).scalar_one()
        assert bal.on_hand_qty == Decimal("10.0000")
        assert bal.reserved_qty == Decimal("10.0000")
        assert bal.available_qty == Decimal("0.0000")


def test_5_duplicate_concurrent_reservation_requests_do_not_double_reserve(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, prod_id, loc_id, sku = _setup_inventory_tenant(client, test_provider_url, on_hand=10)
    org_id = uuid.UUID(headers["X-Organization-ID"])

    vendor = client.post(
        "/api/v1/canonical/vendors",
        headers=headers,
        json={"vendor_code": "V-DUP", "name": "Dup Vendor"},
    ).json()
    order = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={"order_number": "SO-DUP-1", "lines": [{"product_id": prod_id, "sku": sku, "quantity": 6, "unit_price": 0}]},
    ).json()

    session_factory = get_session_factory()
    idem = f"dup-idem-{uuid.uuid4().hex[:8]}"

    def _run_dup(_idx: int) -> str:
        with session_factory() as db:
            ctx = TenantContext(
                organization_id=org_id,
                user_id=None,
                role="owner",
                email="owner@example.com",
                correlation_id=f"corr-{uuid.uuid4().hex[:8]}",
            )
            res = start_order_to_procurement(
                db,
                ctx,
                StartOrderToProcurementRequest(
                    sales_order_id=uuid.UUID(order["id"]),
                    inventory_connection_id=uuid.UUID(conn_id),
                    procurement_connection_id=uuid.UUID(conn_id),
                    location_id=uuid.UUID(loc_id),
                    vendor_id=uuid.UUID(vendor["id"]),
                    idempotency_key=idem,
                ),
            )
            return str(res.id)

    with ThreadPoolExecutor(max_workers=3) as pool:
        exec_ids = list(pool.map(_run_dup, [0, 1, 2]))

    assert len(set(exec_ids)) == 1
    with session_factory() as db:
        bal = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == org_id,
                InventoryBalance.product_id == uuid.UUID(prod_id),
                InventoryBalance.location_id == uuid.UUID(loc_id),
            )
        ).scalar_one()
        assert bal.reserved_qty == Decimal("6.0000")
        assert bal.available_qty == Decimal("4.0000")
        reservations = db.execute(
            select(Reservation).where(
                Reservation.organization_id == org_id,
                Reservation.sales_order_id == uuid.UUID(order["id"]),
            )
        ).scalars().all()
        assert len(reservations) == 1


def test_6_and_7_missing_balance_and_multiple_locations_handled_explicitly(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, prod_id, loc1_id, sku = _setup_inventory_tenant(client, test_provider_url, on_hand=10)
    vendor = client.post(
        "/api/v1/canonical/vendors",
        headers=headers,
        json={"vendor_code": "V-WH", "name": "Warehouse Vendor"},
    ).json()

    # 6. Missing inventory balance at an explicit location -> 422
    loc_empty = client.post(
        "/api/v1/canonical/inventory-locations",
        headers=headers,
        json={"code": "WH-EMPTY", "name": "Empty Warehouse"},
    ).json()
    order = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={"order_number": "SO-WH-1", "lines": [{"product_id": prod_id, "sku": sku, "quantity": 4, "unit_price": 0}]},
    ).json()
    missing_resp = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={
            "sales_order_id": order["id"],
            "inventory_connection_id": conn_id,
            "procurement_connection_id": conn_id,
            "location_id": loc_empty["id"],
            "vendor_id": vendor["id"],
            "idempotency_key": f"wh-missing-{uuid.uuid4().hex[:6]}",
        },
    )
    assert missing_resp.status_code == 422, missing_resp.text
    assert missing_resp.json()["error"]["code"] == "inventory_balance_not_found"

    # 7. Add a second warehouse balance for the same product -> omitting location_id raises 422 ambiguous_inventory_location
    loc2 = client.post(
        "/api/v1/canonical/inventory-locations",
        headers=headers,
        json={"code": "WH-SEC", "name": "Secondary Warehouse"},
    ).json()
    assert (
        client.put(
            "/api/v1/canonical/inventory-balances",
            headers=headers,
            json={"product_id": prod_id, "location_id": loc2["id"], "on_hand_qty": 20, "reserved_qty": 0},
        ).status_code
        == 200
    )

    ambig_resp = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={
            "sales_order_id": order["id"],
            "inventory_connection_id": conn_id,
            "procurement_connection_id": conn_id,
            "vendor_id": vendor["id"],
            "idempotency_key": f"wh-ambig-{uuid.uuid4().hex[:6]}",
        },
    )
    assert ambig_resp.status_code == 422, ambig_resp.text
    assert ambig_resp.json()["error"]["code"] == "ambiguous_inventory_location"

    # Specifying location_id explicitly selects the exact warehouse!
    ok_resp = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={
            "sales_order_id": order["id"],
            "inventory_connection_id": conn_id,
            "procurement_connection_id": conn_id,
            "location_id": loc2["id"],
            "vendor_id": vendor["id"],
            "idempotency_key": f"wh-ok-{uuid.uuid4().hex[:6]}",
        },
    )
    assert ok_resp.status_code == 201, ok_resp.text
    assert ok_resp.json()["status"] == "completed"
    assert ok_resp.json()["context_payload"]["reserved_qty"] == 4.0


def test_8_9_10_cross_tenant_rejection_and_ownership_enforcement(
    client: TestClient, test_provider_url: str
) -> None:
    headers_a, conn_a, prod_a, loc_a, _sku_a = _setup_inventory_tenant(
        client, test_provider_url, org_name="Tenant A Inv"
    )
    headers_b, conn_b, prod_b, loc_b, _sku_b = _setup_inventory_tenant(
        client, test_provider_url, org_name="Tenant B Inv"
    )

    # 8. Cross-tenant product reference rejected (404)
    r_prod = client.put(
        "/api/v1/canonical/inventory-balances",
        headers=headers_a,
        json={"product_id": prod_b, "location_id": loc_a, "on_hand_qty": 5, "reserved_qty": 0},
    )
    assert r_prod.status_code == 404

    # 9. Cross-tenant location reference rejected (404)
    r_loc = client.put(
        "/api/v1/canonical/inventory-balances",
        headers=headers_a,
        json={"product_id": prod_a, "location_id": loc_b, "on_hand_qty": 5, "reserved_qty": 0},
    )
    assert r_loc.status_code == 404

    # 10. Ownership policy enforced during inventory updates
    # Configure conn_a as authoritative_source for inventory_balance
    pol = client.put(
        "/api/v1/ownership/policies",
        headers=headers_a,
        json={
            "entity_type": "inventory_balance",
            "field_name": "*",
            "strategy": "authoritative_source",
            "authoritative_connection_id": conn_a,
        },
    )
    assert pol.status_code in (200, 201), pol.text

    # Unauthorized update (no source_connection_id) -> 409 ownership_policy_violation
    unauth = client.put(
        "/api/v1/canonical/inventory-balances",
        headers=headers_a,
        json={"product_id": prod_a, "location_id": loc_a, "on_hand_qty": 99, "reserved_qty": 0},
    )
    assert unauth.status_code == 409, unauth.text
    assert unauth.json()["error"]["code"] == "ownership_policy_violation"

    # Authorized update (from authoritative conn_a) -> 200
    auth_upd = client.put(
        "/api/v1/canonical/inventory-balances",
        headers=headers_a,
        json={
            "product_id": prod_a,
            "location_id": loc_a,
            "on_hand_qty": 25,
            "reserved_qty": 0,
            "provenance": {"source_connection_id": conn_a},
        },
    )
    assert auth_upd.status_code == 200, auth_upd.text
    assert Decimal(str(auth_upd.json()["on_hand_qty"])) == Decimal("25.0000")


def test_11_and_12_sync_materialization_and_local_hold_failure_release(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, prod_id, loc_id, sku = _setup_inventory_tenant(client, test_provider_url, on_hand=10)
    org_id = uuid.UUID(headers["X-Organization-ID"])

    # 11. Sync-engine inventory materialization preserves behavior with FOR UPDATE
    session_factory = get_session_factory()
    with session_factory() as db:
        loc = db.get(InventoryLocation, uuid.UUID(loc_id))
        assert loc is not None
        # Configure conn_id as authoritative for inventory_balance
        client.put(
            "/api/v1/ownership/policies",
            headers=headers,
            json={
                "entity_type": "inventory_balance",
                "field_name": "*",
                "strategy": "authoritative_source",
                "authoritative_connection_id": conn_id,
            },
        )
        ev = SyncEvent(
            organization_id=org_id,
            connection_id=uuid.UUID(conn_id),
            source_mode="pull",
            dedup_key=f"sync-inv-{uuid.uuid4().hex[:8]}",
            external_resource="inventory_balance",
            canonical_entity_type="inventory_balance",
            external_record_id=f"{sku}:{loc.code}",
            payload_hash="hash-inv",
            payload={"sku": sku, "location_code": loc.code, "on_hand_qty": 15, "reserved_qty": 0},
            correlation_id="corr-sync",
            status="pending",
        )
        db.add(ev)
        db.flush()
        res = _upsert_canonical_from_mapped(
            db,
            event=ev,
            canonical_data={
                "sku": sku,
                "location_code": loc.code,
                "on_hand_qty": 15,
                "reserved_qty": 0,
                "available_qty": 15,
            },
            unknown_fields={},
        )
        assert res.entity_id is not None
        db.commit()

        bal = db.get(InventoryBalance, res.entity_id)
        assert bal is not None
        assert bal.on_hand_qty == Decimal("15.0000")
        assert bal.available_qty == Decimal("15.0000")

    # 12. Definitive external failure releases local hold cleanly
    vendor = client.post(
        "/api/v1/canonical/vendors",
        headers=headers,
        json={"vendor_code": "V-FAIL", "name": "Fail Vendor"},
    ).json()
    order = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={"order_number": "SO-FAIL-1", "lines": [{"product_id": prod_id, "sku": sku, "quantity": 5, "unit_price": 0}]},
    ).json()
    httpx.post(
        f"{test_provider_url}/__test__/faults",
        json={"fail_write_mode": "reject_before_write", "fail_write_remaining": 1},
        timeout=5.0,
    )
    fail_resp = client.post(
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
    assert fail_resp.status_code == 201
    assert fail_resp.json()["status"] == "failed"

    with session_factory() as db:
        bal = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == org_id,
                InventoryBalance.product_id == uuid.UUID(prod_id),
                InventoryBalance.location_id == uuid.UUID(loc_id),
            )
        ).scalar_one()
        assert bal.reserved_qty == Decimal("0.0000")
        assert bal.available_qty == Decimal("15.0000")
