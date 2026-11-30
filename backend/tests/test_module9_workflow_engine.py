from __future__ import annotations

import uuid

import httpx
from fastapi.testclient import TestClient

from tests.conftest import auth_headers, register_tenant
from tests.test_module1_connector_registry import _sample_test_provider_manifest


def _setup_o2p_scenario(
    client: TestClient, test_provider_url: str
) -> tuple[dict[str, str], str, str, str]:
    tenant = register_tenant(client, org_name="Workflow Corp")
    org_id = tenant["active_organization"]["id"]
    headers = auth_headers(tenant["access_token"], org_id)

    m = client.post("/api/v1/connectors", headers=headers, json=_sample_test_provider_manifest("1.0.0")).json()
    conn = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": m["id"],
            "name": "Local Test IMS/Procurement",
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
    assert client.post(
        f"/api/v1/connections/{conn_id}/definitions/{defn['id']}/activate", headers=headers
    ).status_code == 200

    # Create canonical product, warehouse, inventory (available=8), vendor, and sales order (qty=15)
    prod = client.post(
        "/api/v1/canonical/products",
        headers=headers,
        json={"sku": "VALVE-42", "name": "Control Valve", "unit_cost": 100.0},
    ).json()
    loc = client.post(
        "/api/v1/canonical/inventory-locations",
        headers=headers,
        json={"code": "WH-MAIN", "name": "Main Warehouse"},
    ).json()
    client.put(
        "/api/v1/canonical/inventory-balances",
        headers=headers,
        json={
            "product_id": prod["id"],
            "location_id": loc["id"],
            "on_hand_qty": 10,
            "reserved_qty": 2,
            "available_qty": 8,
        },
    )
    vendor = client.post(
        "/api/v1/canonical/vendors",
        headers=headers,
        json={"vendor_code": "V-001", "name": "Acme Valves Supplier"},
    ).json()
    order = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={
            "order_number": "SO-2001",
            "lines": [{"product_id": prod["id"], "sku": "VALVE-42", "quantity": 15, "unit_price": 125.0}],
        },
    ).json()
    return headers, conn_id, order["id"], vendor["id"]


def test_order_to_procurement_workflow_approval_enforcement_and_compensation(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, order_id, vendor_id = _setup_o2p_scenario(client, test_provider_url)
    org_id = headers["X-Organization-ID"]

    from app.core.database import get_session_factory
    from app.modules.canonical_model.models import ExternalRecordLink

    with get_session_factory()() as db:
        db.add(ExternalRecordLink(
            organization_id=uuid.UUID(org_id), connection_id=uuid.UUID(conn_id),
            canonical_entity_type="vendor", canonical_entity_id=uuid.UUID(vendor_id),
            external_resource="vendors", external_record_id="LOCAL-SUPPLIER-1",
        ))
        db.commit()

    # Add an operator (non-approver) to test approval gate RBAC enforcement
    client.post(
        "/api/v1/memberships",
        headers=headers,
        json={
            "email": "operator-wf@example.com",
            "full_name": "Ops User",
            "password": "OperatorPassword1!",
            "role": "operator",
        },
    )
    op_token = client.post(
        "/api/v1/auth/login",
        json={"email": "operator-wf@example.com", "password": "OperatorPassword1!"},
    ).json()["access_token"]
    op_headers = auth_headers(op_token, org_id)

    assigned = client.post("/api/v1/memberships", headers=headers, json={
        "email": "assigned-wf@example.com", "full_name": "Assigned Approver",
        "password": "ApproverFixturePassword1!", "role": "approver",
    })
    assert assigned.status_code == 201, assigned.text
    assigned_id = assigned.json()["user_id"]
    assigned_login = client.post("/api/v1/auth/login", json={
        "email": "assigned-wf@example.com", "password": "ApproverFixturePassword1!",
    })
    assigned_headers = auth_headers(assigned_login.json()["access_token"], org_id)

    # 1. Operator starts Order-to-Procurement workflow
    started = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=op_headers,
        json={
            "sales_order_id": order_id,
            "inventory_connection_id": conn_id,
            "procurement_connection_id": conn_id,
            "approver_user_id": assigned_id,
        },
    )
    assert started.status_code == 201, started.text
    wf = started.json()
    assert wf["status"] == "awaiting_approval"
    assert wf["context_payload"]["reserved_qty"] == 8.0
    assert wf["context_payload"]["shortage_qty"] == 7.0
    assert wf["steps"][1]["status"] == "completed"
    assert wf["steps"][1]["external_operation_ref"] is not None
    assert wf["context_payload"]["vendor_id"] == vendor_id
    assert wf["steps"][2]["output_payload"]["vendor_selection"] == "recommended"
    assert wf["steps"][2]["output_payload"]["vendor_name"] == "Acme Valves Supplier"
    assert wf["steps"][3]["status"] == "awaiting_approval"

    # 2. Operator CANNOT approve the procurement approval gate (403 Forbidden!)
    denied = client.post(
        f"/api/v1/workflows/executions/{wf['id']}/approve",
        headers=op_headers,
        json={"decision": "approve"},
    )
    assert denied.status_code == 403

    not_assigned = client.post(
        f"/api/v1/workflows/executions/{wf['id']}/approve", headers=headers, json={"decision": "approve"}
    )
    assert not_assigned.status_code == 403

    # 3. The assigned approver authorizes the purchase order.
    approved = client.post(
        f"/api/v1/workflows/executions/{wf['id']}/approve",
        headers=assigned_headers,
        json={"decision": "approve", "notes": "Budget approved for shortage of 7 units"},
    )
    assert approved.status_code == 200, approved.text
    done = approved.json()
    assert done["status"] == "awaiting_receipt"
    assert done["steps"][4]["status"] == "completed"
    assert done["steps"][4]["external_operation_ref"] is not None

    # Verify PurchaseOrderReference persisted
    po_refs = client.get("/api/v1/canonical/purchase-order-references", headers=headers).json()
    assert len(po_refs) == 1
    assert po_refs[0]["external_po_id"] == done["steps"][4]["external_operation_ref"]

    # 4. Compensate releases external reservation (supported by manifest!)
    comp = client.post(f"/api/v1/workflows/executions/{wf['id']}/compensate", headers=headers)
    assert comp.status_code == 200
    assert comp.json()["status"] == "compensated"


def test_external_write_failure_never_claims_reservation_success(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, order_id, vendor_id = _setup_o2p_scenario(client, test_provider_url)

    # Inject pre-commit upstream write failure (HTTP 502)
    httpx.post(
        f"{test_provider_url}/__test__/faults",
        json={"fail_write_mode": "reject_before_write", "fail_write_remaining": 1},
        timeout=5.0,
    )

    resp = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={
            "sales_order_id": order_id,
            "inventory_connection_id": conn_id,
            "procurement_connection_id": conn_id,
            "vendor_id": vendor_id,
        },
    )
    assert resp.status_code == 201
    wf = resp.json()
    assert wf["status"] == "failed"
    assert wf["steps"][1]["status"] == "failed"
    assert wf["steps"][1]["external_operation_ref"] is None

    # Canonical reservation MUST be marked failed, NEVER confirmed!
    reservations = client.get("/api/v1/canonical/reservations", headers=headers).json()
    assert len(reservations) == 1
    assert reservations[0]["status"] == "failed"


def test_uncertain_write_outcome_reconciles_without_duplicate_side_effects(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, order_id, vendor_id = _setup_o2p_scenario(client, test_provider_url)

    # Provider commits reservation, THEN returns 504 Gateway Timeout (uncertain outcome!)
    httpx.post(
        f"{test_provider_url}/__test__/faults",
        json={"fail_write_mode": "fail_after_write_uncertain", "fail_write_remaining": 1},
        timeout=5.0,
    )

    resp = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={
            "sales_order_id": order_id,
            "inventory_connection_id": conn_id,
            "procurement_connection_id": conn_id,
            "vendor_id": vendor_id,
        },
    )
    assert resp.status_code == 201
    wf = resp.json()
    assert wf["status"] == "uncertain_outcome"
    assert wf["steps"][1]["status"] == "uncertain_outcome"

    # Exactly 1 write happened on provider so far
    writes_before = httpx.get(f"{test_provider_url}/__test__/writes", timeout=5.0).json()["writes"]
    assert len(writes_before) == 1

    # Reconcile BEFORE retrying -> detects already-committed external reservation & avoids duplicate write!
    rec = client.post(
        f"/api/v1/workflows/executions/{wf['id']}/reconcile",
        headers=headers,
    )
    assert rec.status_code == 200, rec.text
    rec_wf = rec.json()
    assert rec_wf["status"] == "awaiting_approval"
    assert rec_wf["steps"][1]["output_payload"]["recovered_via_reconciliation"] is True
    assert rec_wf["steps"][1]["external_operation_ref"] == writes_before[0]["ext_id"]

    # Still ONLY 1 write on provider — ZERO duplicate side effects!
    writes_after = httpx.get(f"{test_provider_url}/__test__/writes", timeout=5.0).json()["writes"]
    assert len(writes_after) == 1
