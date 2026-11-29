from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory, utcnow
from app.core.errors import RCHError
from app.core.security import TenantContext
from app.modules.canonical_model.models import InventoryBalance, Reservation, StockMovement
from app.modules.workflow_engine.models import WorkflowExecution
from app.modules.workflow_engine.service import reconcile_uncertain_workflow
from tests.conftest import auth_headers, register_tenant
from tests.test_module1_connector_registry import _sample_test_provider_manifest
from tests.test_phase4e_compensation import _start_and_confirm_reservation


def test_1_crash_after_delete_before_external_released_recovers_via_lookup(
    client: TestClient, test_provider_url: str
) -> None:
    headers, _conn_id, _order_id, wf = _start_and_confirm_reservation(client, test_provider_url)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    exec_id = uuid.UUID(wf["id"])
    res_id = uuid.UUID(wf["context_payload"]["reservation_id"])
    ext_ref = wf["context_payload"]["external_reservation_ref"]
    session_factory = get_session_factory()

    # Simulate: Stage 2 DELETE actually succeeded on provider, THEN process crashed before persisting external_released
    del_resp = httpx.delete(
        f"{test_provider_url}/api/reservations/{ext_ref}",
        headers={"X-API-Key": "test-api-key-valid"},
        timeout=5.0,
    )
    assert del_resp.status_code == 200

    stale_ts = (utcnow() - timedelta(seconds=60)).isoformat()
    with session_factory() as db:
        ex = db.get(WorkflowExecution, exec_id)
        assert ex is not None
        cfg = dict(ex.context_payload)
        cfg["compensation_state"] = "pending"
        cfg["compensation_started_at"] = stale_ts
        cfg["compensation_idempotency_key"] = f"{ex.idempotency_key}:compensate:{res_id}"
        ex.context_payload = cfg
        db.commit()

    # Track calls to execute_connection_request: should ONLY call get_reservation (404), NEVER delete_reservation!
    called_resources: list[str] = []
    from app.modules.integration_engine.service import execute_connection_request as real_exec

    def _spy_exec(db, ctx, conn_id, payload, **kwargs):
        called_resources.append(payload.resource_name)
        return real_exec(db, ctx, conn_id, payload, **kwargs)

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_spy_exec):
        rec = client.post(f"/api/v1/workflows/executions/{exec_id}/compensate", headers=headers)
        assert rec.status_code == 200, rec.text

    assert called_resources == ["get_reservation"], called_resources
    assert rec.json()["status"] == "compensated"
    assert rec.json()["context_payload"]["compensation_state"] == "completed"

    with session_factory() as db:
        bal = db.execute(select(InventoryBalance).where(InventoryBalance.organization_id == org_id)).scalar_one()
        assert bal.reserved_qty == Decimal("2.0000")
        assert bal.available_qty == Decimal("8.0000")
        movements = db.execute(
            select(StockMovement).where(
                StockMovement.organization_id == org_id,
                StockMovement.movement_type == "release",
                StockMovement.reference_type == "reservation",
                StockMovement.reference_id == str(res_id),
            )
        ).scalars().all()
        assert len(movements) == 1


def test_2_delete_504_but_provider_deleted_reconcile_confirms_and_finalizes(
    client: TestClient, test_provider_url: str
) -> None:
    headers, _conn_id, _order_id, wf = _start_and_confirm_reservation(client, test_provider_url)
    ext_ref = wf["context_payload"]["external_reservation_ref"]

    # Provider actually deleted reservation, but RCH saw 504 timeout
    del_resp = httpx.delete(
        f"{test_provider_url}/api/reservations/{ext_ref}",
        headers={"X-API-Key": "test-api-key-valid"},
        timeout=5.0,
    )
    assert del_resp.status_code == 200
    with patch(
        "app.modules.workflow_engine.service.execute_connection_request",
        side_effect=RCHError(
            status_code=504,
            error_category="timeout",
            code="upstream_timeout",
            message="504 during DELETE",
            details={"upstream_status": 504},
        ),
    ):
        r = client.post(f"/api/v1/workflows/executions/{wf['id']}/compensate", headers=headers)
        assert r.status_code == 504

    assert client.get(f"/api/v1/workflows/executions/{wf['id']}", headers=headers).json()["status"] == "uncertain_outcome"

    # Reconcile probes real test_provider GET (404), skips DELETE, and finalizes!
    rec = client.post(f"/api/v1/workflows/executions/{wf['id']}/reconcile", headers=headers)
    assert rec.status_code == 200, rec.text
    assert rec.json()["status"] == "compensated"

    # Repeated reconcile is idempotent
    rec2 = client.post(f"/api/v1/workflows/executions/{wf['id']}/reconcile", headers=headers)
    assert rec2.status_code == 200
    assert rec2.json()["status"] == "compensated"


def test_3_delete_504_and_provider_did_not_delete_reconcile_retries_delete(
    client: TestClient, test_provider_url: str
) -> None:
    headers, _conn_id, _order_id, wf = _start_and_confirm_reservation(client, test_provider_url)

    # Simulate 504 timeout BEFORE provider deleted reservation (reservation still exists on test_provider!)
    with patch(
        "app.modules.workflow_engine.service.execute_connection_request",
        side_effect=RCHError(
            status_code=504,
            error_category="timeout",
            code="upstream_timeout",
            message="504 during DELETE",
            details={"upstream_status": 504},
        ),
    ):
        r = client.post(f"/api/v1/workflows/executions/{wf['id']}/compensate", headers=headers)
        assert r.status_code == 504

    # Reconcile probes GET (200 -> still active), safely retries DELETE (200), and finalizes!
    rec = client.post(f"/api/v1/workflows/executions/{wf['id']}/reconcile", headers=headers)
    assert rec.status_code == 200, rec.text
    assert rec.json()["status"] == "compensated"
    bals = client.get("/api/v1/canonical/inventory-balances", headers=headers).json()
    assert Decimal(str(bals[0]["reserved_qty"])) == Decimal("2.0000")
    assert Decimal(str(bals[0]["available_qty"])) == Decimal("8.0000")


def test_4_lookup_unsupported_preserves_hold_and_requires_human_intervention(
    client: TestClient, test_provider_url: str
) -> None:
    tenant = register_tenant(client, org_name="No Lookup Corp")
    org_id = tenant["active_organization"]["id"]
    headers = auth_headers(tenant["access_token"], org_id)

    manifest = _sample_test_provider_manifest("1.0.0")
    m = client.post("/api/v1/connectors", headers=headers, json=manifest).json()
    conn = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": m["id"],
            "name": "No-Lookup IMS",
            "auth_method": "api_key",
            "base_url": test_provider_url,
        },
    ).json()
    conn_id = conn["id"]
    client.post(f"/api/v1/connections/{conn_id}/credentials", headers=headers, json={"api_key": "test-api-key-valid"})
    defn = client.post(
        f"/api/v1/connections/{conn_id}/definitions",
        headers=headers,
        json={
            "base_url": test_provider_url,
            "resources": [
                {"name": "create_reservation", "method": "POST", "path": "/api/reservations"},
                {"name": "delete_reservation", "method": "DELETE", "path": "/api/reservations/{ext_id}"},
                {"name": "create_purchase_order", "method": "POST", "path": "/api/purchase-orders"},
            ],
        },
    ).json()
    assert client.post(f"/api/v1/connections/{conn_id}/definitions/{defn['id']}/activate", headers=headers).status_code == 200

    prod = client.post("/api/v1/canonical/products", headers=headers, json={"sku": "NL-1", "name": "NoLookup", "unit_cost": 10}).json()
    loc = client.post("/api/v1/canonical/inventory-locations", headers=headers, json={"code": "WH-NL", "name": "WH"}).json()
    client.put("/api/v1/canonical/inventory-balances", headers=headers, json={"product_id": prod["id"], "location_id": loc["id"], "on_hand_qty": 10, "reserved_qty": 0})
    vendor = client.post("/api/v1/canonical/vendors", headers=headers, json={"vendor_code": "V-NL", "name": "V"}).json()
    order = client.post("/api/v1/canonical/sales-orders", headers=headers, json={"order_number": "SO-NL", "lines": [{"product_id": prod["id"], "sku": "NL-1", "quantity": 5, "unit_price": 0}]}).json()

    wf = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={"sales_order_id": order["id"], "inventory_connection_id": conn_id, "procurement_connection_id": conn_id, "vendor_id": vendor["id"]},
    ).json()

    # Make compensation stale pending
    session_factory = get_session_factory()
    with session_factory() as db:
        ex = db.get(WorkflowExecution, uuid.UUID(wf["id"]))
        assert ex is not None
        cfg = dict(ex.context_payload)
        cfg["compensation_state"] = "pending"
        cfg["compensation_started_at"] = (utcnow() - timedelta(seconds=60)).isoformat()
        ex.context_payload = cfg
        db.commit()

    # Recovery must fail with 409 reconciliation_required without calling DELETE!
    with patch("app.modules.workflow_engine.service.execute_connection_request") as mock_exec:
        r = client.post(f"/api/v1/workflows/executions/{wf['id']}/compensate", headers=headers)
        assert r.status_code == 409, r.text
        assert r.json()["error"]["code"] == "reconciliation_required"
        mock_exec.assert_not_called()

    wf_after = client.get(f"/api/v1/workflows/executions/{wf['id']}", headers=headers).json()
    assert wf_after["status"] == "needs_human_intervention"
    bals = client.get("/api/v1/canonical/inventory-balances", headers=headers).json()
    assert Decimal(str(bals[0]["reserved_qty"])) == Decimal("5.0000")


def test_5_lookup_timeout_preserves_hold_and_concurrent_recovery_is_safe(
    client: TestClient, test_provider_url: str
) -> None:
    headers, _conn_id, _order_id, wf = _start_and_confirm_reservation(client, test_provider_url)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    exec_id = uuid.UUID(wf["id"])
    res_id = uuid.UUID(wf["context_payload"]["reservation_id"])
    ext_ref = wf["context_payload"]["external_reservation_ref"]
    session_factory = get_session_factory()

    # Set uncertain compensation state
    with session_factory() as db:
        ex = db.get(WorkflowExecution, exec_id)
        assert ex is not None
        cfg = dict(ex.context_payload)
        cfg["compensation_state"] = "uncertain"
        ex.status = "uncertain_outcome"
        ex.context_payload = cfg
        db.commit()

    # 5. Lookup itself times out -> preserves hold and never issues DELETE
    with patch(
        "app.modules.workflow_engine.service.execute_connection_request",
        side_effect=RCHError(
            status_code=504,
            error_category="timeout",
            code="upstream_timeout",
            message="Lookup timed out",
            details={"upstream_status": 504},
        ),
    ):
        r5 = client.post(f"/api/v1/workflows/executions/{exec_id}/reconcile", headers=headers)
        assert r5.status_code == 504

    bals = client.get("/api/v1/canonical/inventory-balances", headers=headers).json()
    assert Decimal(str(bals[0]["reserved_qty"])) == Decimal("10.0000")

    # Cross-tenant reconcile rejected (404)
    other = register_tenant(client, org_name="Other Rec Org")
    other_headers = auth_headers(other["access_token"], other["active_organization"]["id"])
    assert client.post(f"/api/v1/workflows/executions/{exec_id}/reconcile", headers=other_headers).status_code == 404

    # Concurrent recovery when provider already deleted reservation
    del_resp = httpx.delete(
        f"{test_provider_url}/api/reservations/{ext_ref}",
        headers={"X-API-Key": "test-api-key-valid"},
        timeout=5.0,
    )
    assert del_resp.status_code == 200

    def _run_rec(_idx: int) -> str:
        with session_factory() as db:
            ctx = TenantContext(
                organization_id=org_id,
                user_id=None,
                role="owner",
                email="owner@example.com",
                correlation_id=f"corr-{uuid.uuid4().hex[:8]}",
            )
            try:
                return reconcile_uncertain_workflow(db, ctx, exec_id).status
            except RCHError as exc:
                return f"error:{exc.code}"

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_run_rec, [0, 1, 2, 3]))

    assert all(r in ("compensated", "error:compensation_in_progress") for r in results), results
    assert "compensated" in results

    with session_factory() as db:
        bal = db.execute(select(InventoryBalance).where(InventoryBalance.organization_id == org_id)).scalar_one()
        assert bal.reserved_qty == Decimal("2.0000")
        assert bal.available_qty == Decimal("8.0000")
        movements = db.execute(
            select(StockMovement).where(
                StockMovement.organization_id == org_id,
                StockMovement.movement_type == "release",
                StockMovement.reference_type == "reservation",
                StockMovement.reference_id == str(res_id),
            )
        ).scalars().all()
        assert len(movements) == 1
