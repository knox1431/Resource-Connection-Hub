from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.database import get_session_factory
from app.core.errors import RCHError
from app.core.security import TenantContext
from app.modules.canonical_model.models import InventoryBalance, Reservation, StockMovement
from app.modules.workflow_engine.models import WorkflowExecution
from app.modules.workflow_engine.service import compensate_workflow
from tests.conftest import auth_headers, register_tenant
from tests.test_module9_workflow_engine import _setup_o2p_scenario


def _start_and_confirm_reservation(
    client: TestClient, test_provider_url: str
) -> tuple[dict[str, str], str, str, dict]:
    headers, conn_id, order_id, vendor_id = _setup_o2p_scenario(client, test_provider_url)
    started = client.post(
        "/api/v1/workflows/order-to-procurement",
        headers=headers,
        json={
            "sales_order_id": order_id,
            "inventory_connection_id": conn_id,
            "procurement_connection_id": conn_id,
            "vendor_id": vendor_id,
        },
    )
    assert started.status_code == 201, started.text
    wf = started.json()
    assert wf["status"] == "awaiting_approval"
    assert wf["context_payload"]["reserved_qty"] == 8.0
    return headers, conn_id, order_id, wf


def test_1_2_3_4_compensation_restores_inventory_and_is_idempotent(
    client: TestClient, test_provider_url: str
) -> None:
    headers, _conn_id, _order_id, wf = _start_and_confirm_reservation(client, test_provider_url)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    res_id = uuid.UUID(wf["context_payload"]["reservation_id"])

    # Before compensation: on_hand=10, reserved=10 (2 initial + 8 reserved), available=0
    bals_before = client.get("/api/v1/canonical/inventory-balances", headers=headers).json()
    assert Decimal(str(bals_before[0]["reserved_qty"])) == Decimal("10.0000")
    assert Decimal(str(bals_before[0]["available_qty"])) == Decimal("0.0000")

    # 1, 2, 3: Compensate restores exact reserved_qty (10 - 8 = 2) and available_qty (10 - 2 = 8)
    comp1 = client.post(f"/api/v1/workflows/executions/{wf['id']}/compensate", headers=headers)
    assert comp1.status_code == 200, comp1.text
    c1 = comp1.json()
    assert c1["status"] == "compensated"
    assert c1["context_payload"]["compensation_state"] == "completed"

    bals_after = client.get("/api/v1/canonical/inventory-balances", headers=headers).json()
    assert Decimal(str(bals_after[0]["reserved_qty"])) == Decimal("2.0000")
    assert Decimal(str(bals_after[0]["available_qty"])) == Decimal("8.0000")

    # 3: Exactly one release StockMovement linked to Reservation
    session_factory = get_session_factory()
    with session_factory() as db:
        movements = db.execute(
            select(StockMovement).where(
                StockMovement.organization_id == org_id,
                StockMovement.movement_type == "release",
                StockMovement.reference_type == "reservation",
                StockMovement.reference_id == str(res_id),
            )
        ).scalars().all()
        assert len(movements) == 1
        assert movements[0].quantity_delta == Decimal("8.0000")

        # DB partial unique index rejects duplicate release movement
        dup = StockMovement(
            organization_id=org_id,
            product_id=movements[0].product_id,
            location_id=movements[0].location_id,
            movement_type="release",
            quantity_delta=Decimal("8.0000"),
            reference_type="reservation",
            reference_id=str(res_id),
        )
        db.add(dup)
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    # 4: Repeated compensation is idempotent and does not restore inventory twice
    comp2 = client.post(f"/api/v1/workflows/executions/{wf['id']}/compensate", headers=headers)
    assert comp2.status_code == 200, comp2.text
    assert comp2.json()["status"] == "compensated"

    bals_repeat = client.get("/api/v1/canonical/inventory-balances", headers=headers).json()
    assert Decimal(str(bals_repeat[0]["reserved_qty"])) == Decimal("2.0000")
    assert Decimal(str(bals_repeat[0]["available_qty"])) == Decimal("8.0000")


def test_5_concurrent_compensation_requests_do_not_double_release_real_postgres(
    client: TestClient, test_provider_url: str
) -> None:
    headers, _conn_id, _order_id, wf = _start_and_confirm_reservation(client, test_provider_url)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    exec_id = uuid.UUID(wf["id"])
    res_id = uuid.UUID(wf["context_payload"]["reservation_id"])
    session_factory = get_session_factory()

    def _run_comp(_idx: int) -> str:
        with session_factory() as db:
            ctx = TenantContext(
                organization_id=org_id,
                user_id=None,
                role="owner",
                email="owner@example.com",
                correlation_id=f"corr-{uuid.uuid4().hex[:8]}",
            )
            try:
                res = compensate_workflow(db, ctx, exec_id)
                return res.status
            except RCHError as exc:
                return f"error:{exc.code}"

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(_run_comp, [0, 1, 2, 3]))

    assert all(s in ("compensated", "error:compensation_in_progress") for s in statuses), statuses
    assert "compensated" in statuses, statuses

    with session_factory() as db:
        bal = db.execute(
            select(InventoryBalance).where(InventoryBalance.organization_id == org_id)
        ).scalar_one()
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


def test_6_7_8_external_timeout_failure_and_stage3_crash_recovery(
    client: TestClient, test_provider_url: str
) -> None:
    # 6. External DELETE timeout preserves local hold (uncertain_outcome)
    headers1, _c1, _o1, wf1 = _start_and_confirm_reservation(client, test_provider_url)
    with patch(
        "app.modules.workflow_engine.service.execute_connection_request",
        side_effect=RCHError(
            status_code=504,
            error_category="timeout",
            code="upstream_timeout",
            message="Gateway timeout during external DELETE",
            details={"upstream_status": 504},
        ),
    ):
        r6 = client.post(f"/api/v1/workflows/executions/{wf1['id']}/compensate", headers=headers1)
        assert r6.status_code == 504
    wf1_after = client.get(f"/api/v1/workflows/executions/{wf1['id']}", headers=headers1).json()
    assert wf1_after["status"] == "uncertain_outcome"
    assert wf1_after["context_payload"]["compensation_state"] == "uncertain"
    bals1 = client.get("/api/v1/canonical/inventory-balances", headers=headers1).json()
    assert Decimal(str(bals1[0]["reserved_qty"])) == Decimal("10.0000")

    # 7. External DELETE definitive failure preserves local hold (needs_human_intervention)
    headers2, _c2, _o2, wf2 = _start_and_confirm_reservation(client, test_provider_url)
    with patch(
        "app.modules.workflow_engine.service.execute_connection_request",
        side_effect=RCHError(
            status_code=502,
            error_category="upstream_error",
            code="bad_gateway",
            message="Definitive upstream rejection",
            details={"upstream_status": 502},
        ),
    ):
        r7 = client.post(f"/api/v1/workflows/executions/{wf2['id']}/compensate", headers=headers2)
        assert r7.status_code == 502
    wf2_after = client.get(f"/api/v1/workflows/executions/{wf2['id']}", headers=headers2).json()
    assert wf2_after["status"] == "needs_human_intervention"
    assert wf2_after["context_payload"]["compensation_state"] == "failed"
    bals2 = client.get("/api/v1/canonical/inventory-balances", headers=headers2).json()
    assert Decimal(str(bals2[0]["reserved_qty"])) == Decimal("10.0000")

    # 8. External release succeeds, local Stage 3 fails -> retry recovers WITHOUT re-calling external DELETE
    headers3, _c3, _o3, wf3 = _start_and_confirm_reservation(client, test_provider_url)
    org3 = uuid.UUID(headers3["X-Organization-ID"])
    call_count = 0

    def _mock_delete_ok(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return SimpleNamespace(status_code=200, data={"deleted": True})

    with (
        patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_mock_delete_ok),
        patch(
            "app.modules.workflow_engine.service.record_audit_event",
            side_effect=RuntimeError("Simulated DB crash in Stage 3"),
        ),
    ):
        with pytest.raises(RuntimeError, match="Simulated DB crash in Stage 3"):
            client.post(f"/api/v1/workflows/executions/{wf3['id']}/compensate", headers=headers3)

    assert call_count == 1
    wf3_mid = client.get(f"/api/v1/workflows/executions/{wf3['id']}", headers=headers3).json()
    assert wf3_mid["context_payload"]["compensation_state"] == "external_released"

    # Retry compensation -> skips Stage 2 (call_count stays 1!) and completes Stage 3
    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_mock_delete_ok):
        r8 = client.post(f"/api/v1/workflows/executions/{wf3['id']}/compensate", headers=headers3)
        assert r8.status_code == 200, r8.text
    assert call_count == 1
    assert r8.json()["status"] == "compensated"
    bals3 = client.get("/api/v1/canonical/inventory-balances", headers=headers3).json()
    assert Decimal(str(bals3[0]["reserved_qty"])) == Decimal("2.0000")
    assert Decimal(str(bals3[0]["available_qty"])) == Decimal("8.0000")


def test_9_10_11_12_missing_balance_underflow_cross_tenant_and_state_guards(
    client: TestClient, test_provider_url: str
) -> None:
    headers, _conn_id, _order_id, wf = _start_and_confirm_reservation(client, test_provider_url)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    session_factory = get_session_factory()

    # 11. Cross-tenant execution reference rejected (404)
    other_tenant = register_tenant(client, org_name="Other Tenant Comp")
    other_headers = auth_headers(other_tenant["access_token"], other_tenant["active_organization"]["id"])
    r11 = client.post(f"/api/v1/workflows/executions/{wf['id']}/compensate", headers=other_headers)
    assert r11.status_code == 404

    # 10. Inconsistent reserved_qty (< reservation.quantity) raises explicit reconciliation error (409)
    with session_factory() as db:
        bal = db.execute(
            select(InventoryBalance).where(InventoryBalance.organization_id == org_id)
        ).scalar_one()
        bal.reserved_qty = Decimal("1.0000")
        db.commit()

    r10 = client.post(f"/api/v1/workflows/executions/{wf['id']}/compensate", headers=headers)
    assert r10.status_code == 409, r10.text
    assert r10.json()["error"]["code"] == "inventory_reserved_qty_underflow"

    # 9. Missing InventoryBalance raises explicit reconciliation error (409)
    headers_m, _cm, _om, wf_m = _start_and_confirm_reservation(client, test_provider_url)
    org_m = uuid.UUID(headers_m["X-Organization-ID"])
    with session_factory() as db:
        bal_m = db.execute(
            select(InventoryBalance).where(InventoryBalance.organization_id == org_m)
        ).scalar_one()
        db.delete(bal_m)
        db.commit()

    r9 = client.post(f"/api/v1/workflows/executions/{wf_m['id']}/compensate", headers=headers_m)
    assert r9.status_code == 409, r9.text
    assert r9.json()["error"]["code"] == "inventory_balance_missing"

    # 12. Pending / failed reservations reject unsafe compensation transitions (409)
    headers_s, _cs, _os, wf_s = _start_and_confirm_reservation(client, test_provider_url)
    res_s_id = uuid.UUID(wf_s["context_payload"]["reservation_id"])
    with session_factory() as db:
        res_s = db.get(Reservation, res_s_id)
        assert res_s is not None
        res_s.status = "pending"
        db.commit()
    r12_pending = client.post(f"/api/v1/workflows/executions/{wf_s['id']}/compensate", headers=headers_s)
    assert r12_pending.status_code == 409
    assert r12_pending.json()["error"]["code"] == "reconciliation_required"

    with session_factory() as db:
        res_s = db.get(Reservation, res_s_id)
        assert res_s is not None
        res_s.status = "failed"
        db.commit()
    r12_failed = client.post(f"/api/v1/workflows/executions/{wf_s['id']}/compensate", headers=headers_s)
    assert r12_failed.status_code == 409
    assert r12_failed.json()["error"]["code"] == "invalid_reservation_state"
