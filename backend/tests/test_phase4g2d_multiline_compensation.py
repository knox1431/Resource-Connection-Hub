from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory, utcnow
from app.core.errors import RCHError
from app.core.security import TenantContext
from app.modules.canonical_model.models import InventoryBalance, Reservation, StockMovement
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.integration_engine.service import execute_connection_request as real_exec
from app.modules.workflow_engine.models import WorkflowExecution
from app.modules.workflow_engine.service import compensate_workflow
from tests.conftest import auth_headers, register_tenant
from tests.test_phase4d_inventory_integrity import _setup_inventory_tenant
from tests.test_phase4g2c_multiline_workflow import _add_product_and_balance


def _start_three_line_workflow(
    client: TestClient, test_provider_url: str, *, q1: int = 4, q2: int = 5, q3: int = 3
) -> tuple[dict[str, str], str, str, dict]:
    headers, conn_id, p1_id, loc_id, sku1 = _setup_inventory_tenant(client, test_provider_url, on_hand=10)
    p2_id = _add_product_and_balance(client, headers, loc_id, "SKU-C-2", on_hand=10)
    p3_id = _add_product_and_balance(client, headers, loc_id, "SKU-C-3", on_hand=10)
    vendor = client.post(
        "/api/v1/canonical/vendors", headers=headers, json={"vendor_code": "V-C", "name": "Comp Vendor"}
    ).json()
    order = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={
            "order_number": f"SO-C-{uuid.uuid4().hex[:6]}",
            "lines": [
                {"product_id": p1_id, "sku": sku1, "quantity": q1, "unit_price": 10},
                {"product_id": p2_id, "sku": "SKU-C-2", "quantity": q2, "unit_price": 20},
                {"product_id": p3_id, "sku": "SKU-C-3", "quantity": q3, "unit_price": 30},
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
            "vendor_id": vendor["id"],
        },
    )
    assert wf.status_code == 201, wf.text
    return headers, conn_id, loc_id, wf.json()


def test_1_10_14_15_three_confirmed_reservations_compensated_idempotently_and_tenant_isolated(
    client: TestClient, test_provider_url: str
) -> None:
    headers, _conn_id, _loc_id, wf = _start_three_line_workflow(client, test_provider_url)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    exec_id = uuid.UUID(wf["id"])
    line_res = wf["context_payload"]["line_reservations"]
    assert len(line_res) == 3

    # 15: Cross-tenant compensate & reconcile rejected (404)
    other = register_tenant(client, org_name="Other Comp Org")
    other_headers = auth_headers(other["access_token"], other["active_organization"]["id"])
    assert client.post(f"/api/v1/workflows/executions/{exec_id}/compensate", headers=other_headers).status_code == 404
    assert client.post(f"/api/v1/workflows/executions/{exec_id}/reconcile", headers=other_headers).status_code == 404

    # 1: Compensate all 3 confirmed reservations
    comp1 = client.post(f"/api/v1/workflows/executions/{exec_id}/compensate", headers=headers)
    assert comp1.status_code == 200, comp1.text
    body1 = comp1.json()
    assert body1["status"] == "compensated"
    assert body1["context_payload"]["compensation_state"] == "completed"
    res_comps = body1["context_payload"]["reservation_compensations"]
    assert len(res_comps) == 3
    assert all(v["compensation_state"] == "completed" for v in res_comps.values())

    # 10: Repeated compensation is idempotent and does not issue duplicate DELETEs
    called: list[str] = []

    def _spy(db, ctx, cid, payload, **kwargs):
        called.append(payload.resource_name)
        return real_exec(db, ctx, cid, payload, **kwargs)

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_spy):
        comp2 = client.post(f"/api/v1/workflows/executions/{exec_id}/compensate", headers=headers)
        assert comp2.status_code == 200
        assert comp2.json()["status"] == "compensated"
    assert called == []

    # 14: Exactly one release StockMovement per reservation, and all balances restored to 0 reserved / 10 available
    session_factory = get_session_factory()
    with session_factory() as db:
        bals = db.execute(select(InventoryBalance).where(InventoryBalance.organization_id == org_id)).scalars().all()
        assert len(bals) == 3
        for b in bals:
            assert b.reserved_qty == Decimal("0.0000")
            assert b.available_qty == Decimal("10.0000")

        for lr in line_res:
            rid = lr["reservation_id"]
            res_row = db.get(Reservation, uuid.UUID(rid))
            assert res_row is not None and res_row.status == "released"
            rels = db.execute(
                select(StockMovement).where(
                    StockMovement.organization_id == org_id,
                    StockMovement.movement_type == "release",
                    StockMovement.reference_type == "reservation",
                    StockMovement.reference_id == rid,
                )
            ).scalars().all()
            assert len(rels) == 1


def test_2_3_12_18_partial_multiline_compensation_and_independent_recovery(
    client: TestClient, test_provider_url: str
) -> None:
    """Section 7 exact scenario:
    - Reservation A: DELETE succeeds.
    - Reservation B: DELETE times out (504), but provider actually releases it.
    - Reservation C: DELETE fails definitively (422) and remains active.
    Then reconcile recovers B via GET (404 -> no duplicate DELETE) while A is untouched and C remains held.
    Then C's DELETE succeeds on retry -> workflow becomes compensated!
    """
    headers, _conn_id, _loc_id, wf = _start_three_line_workflow(client, test_provider_url)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    exec_id = uuid.UUID(wf["id"])
    session_factory = get_session_factory()

    with session_factory() as db:
        rows = list(
            db.execute(
                select(Reservation)
                .where(Reservation.workflow_execution_id == exec_id, Reservation.organization_id == org_id)
                .order_by(Reservation.id.asc())
            )
            .scalars()
            .all()
        )
    assert len(rows) == 3
    res_a, res_b, res_c = rows
    ext_a = res_a.external_reservation_ref
    ext_b = res_b.external_reservation_ref
    ext_c = res_c.external_reservation_ref
    assert ext_a and ext_b and ext_c

    calls_round1: list[tuple[str, str | None]] = []

    def _round1_exec(db, ctx, cid, payload, **kwargs):
        ext_id = (payload.path_params or {}).get("ext_id")
        calls_round1.append((payload.resource_name, ext_id))
        if payload.resource_name == "delete_reservation" and ext_id == ext_b:
            # Provider actually deleted B, then returned 504
            del_r = httpx.delete(
                f"{test_provider_url}/api/reservations/{ext_b}",
                headers={"X-API-Key": "test-api-key-valid"},
                timeout=5.0,
            )
            assert del_r.status_code == 200
            raise RCHError(
                status_code=504,
                error_category="timeout",
                code="upstream_timeout",
                message="504 during DELETE B",
                details={"upstream_status": 504},
            )
        if payload.resource_name == "delete_reservation" and ext_id == ext_c:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="provider_rejected_delete",
                message="C cannot be deleted yet",
            )
        return real_exec(db, ctx, cid, payload, **kwargs)

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_round1_exec):
        r1 = client.post(f"/api/v1/workflows/executions/{exec_id}/compensate", headers=headers)
        assert r1.status_code == 200, r1.text

    b1 = r1.json()
    # 18 / 4G.2D.1: Workflow-level status follows precedence (needs_human_intervention > uncertain_outcome)
    # while preserving B's individual 'uncertain' state!
    assert b1["status"] == "needs_human_intervention"
    rc1 = b1["context_payload"]["reservation_compensations"]
    assert rc1[str(res_a.id)]["compensation_state"] == "completed"
    assert rc1[str(res_b.id)]["compensation_state"] == "uncertain"
    assert rc1[str(res_c.id)]["compensation_state"] == "needs_human_intervention"

    # Round 2 (reconcile): A must NOT be touched; B probes GET (404 -> confirmed absent, NO DELETE!); C probes GET (200 -> active) and DELETE fails again
    calls_round2: list[tuple[str, str | None]] = []

    def _round2_exec(db, ctx, cid, payload, **kwargs):
        ext_id = (payload.path_params or {}).get("ext_id")
        calls_round2.append((payload.resource_name, ext_id))
        if payload.resource_name == "delete_reservation" and ext_id == ext_c:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="provider_rejected_delete",
                message="C still active",
            )
        return real_exec(db, ctx, cid, payload, **kwargs)

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_round2_exec):
        r2 = client.post(f"/api/v1/workflows/executions/{exec_id}/reconcile", headers=headers)
        assert r2.status_code == 200, r2.text

    # A never called; B only called get_reservation (never delete_reservation!)
    assert all(ext_id != ext_a for _, ext_id in calls_round2)
    assert ("get_reservation", ext_b) in calls_round2
    assert ("delete_reservation", ext_b) not in calls_round2

    b2 = r2.json()
    assert b2["status"] == "needs_human_intervention"
    rc2 = b2["context_payload"]["reservation_compensations"]
    assert rc2[str(res_a.id)]["compensation_state"] == "completed"
    assert rc2[str(res_b.id)]["compensation_state"] == "completed"
    assert rc2[str(res_b.id)]["last_reconciliation_result"] == "confirmed_absent"
    assert rc2[str(res_c.id)]["compensation_state"] == "needs_human_intervention"

    # Round 3: C's issue is resolved on provider -> reconcile recovers ONLY C!
    calls_round3: list[tuple[str, str | None]] = []

    def _round3_exec(db, ctx, cid, payload, **kwargs):
        ext_id = (payload.path_params or {}).get("ext_id")
        calls_round3.append((payload.resource_name, ext_id))
        return real_exec(db, ctx, cid, payload, **kwargs)

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_round3_exec):
        r3 = client.post(f"/api/v1/workflows/executions/{exec_id}/reconcile", headers=headers)
        assert r3.status_code == 200, r3.text

    assert calls_round3 == [("get_reservation", ext_c), ("delete_reservation", ext_c)]
    b3 = r3.json()
    assert b3["status"] == "compensated"
    assert b3["context_payload"]["compensation_state"] == "completed"

    with session_factory() as db:
        for r in rows:
            rels = db.execute(
                select(StockMovement).where(
                    StockMovement.organization_id == org_id,
                    StockMovement.movement_type == "release",
                    StockMovement.reference_type == "reservation",
                    StockMovement.reference_id == str(r.id),
                )
            ).scalars().all()
            assert len(rels) == 1


def test_4_5_6_creation_uncertainty_and_failure_during_compensation(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id, _loc_id, wf = _start_three_line_workflow(client, test_provider_url, q1=4, q2=5, q3=3)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    exec_id = uuid.UUID(wf["id"])
    session_factory = get_session_factory()

    with session_factory() as db:
        rows = list(
            db.execute(
                select(Reservation)
                .where(Reservation.workflow_execution_id == exec_id, Reservation.organization_id == org_id)
                .order_by(Reservation.id.asc())
            )
            .scalars()
            .all()
        )
        res_created_timeout, res_absent_timeout, res_confirmed = rows
        # Simulate:
        # 4: res_created_timeout timed out during creation AFTER provider created it (external_reservation_ref=None locally)
        res_created_timeout.status = "uncertain"
        res_created_timeout.external_reservation_ref = None
        # 5: res_absent_timeout timed out during creation and provider NEVER created it (creation_idempotency_key -> 404)
        res_absent_timeout.status = "uncertain"
        res_absent_timeout.external_reservation_ref = None

        ex = db.get(WorkflowExecution, exec_id)
        assert ex is not None
        cfg = dict(ex.context_payload or {})
        step1_idem = f"wf-{str(exec_id).replace('-', '')[:12]}-reserve_available_stock"
        # Use the real creation idempotency keys from line_reservations (copy list/dicts for JSONB dirty tracking)
        new_lps = []
        for raw_lp in cfg["line_reservations"]:
            lp = dict(raw_lp)
            if lp["reservation_id"] in (str(res_created_timeout.id), str(res_absent_timeout.id)):
                lp["status"] = "uncertain"
                lp["external_reservation_ref"] = None
                if lp["reservation_id"] == str(res_absent_timeout.id):
                    lp["idempotency_key"] = f"{step1_idem}:never-created-{uuid.uuid4().hex[:6]}"
            new_lps.append(lp)
        cfg["line_reservations"] = new_lps
        ex.context_payload = cfg
        db.commit()

    # Provider lookup for res_created_timeout returns its created ext_id (via creation idempotency key lookup),
    # while res_absent_timeout returns 404 -> local hold released safely without DELETE!
    real_ext_created = None
    with session_factory() as db:
        # Find the real ext_id created earlier on test_provider
        ex = db.get(WorkflowExecution, exec_id)
        assert ex is not None
        real_ext_created = ex.context_payload["external_reservation_ref"]

    def _creation_lookup_exec(db, ctx, cid, payload, **kwargs):
        ext_id = (payload.path_params or {}).get("ext_id")
        if payload.resource_name == "get_reservation" and ext_id and ext_id.endswith(str(res_created_timeout.id)):
            # Simulate provider honoring creation idempotency lookup and returning the created reservation!
            return type(
                "Res",
                (),
                {"data": {"ext_id": res_confirmed.external_reservation_ref if False else f"RESE-REC-{res_created_timeout.id}"}},
            )()
        if payload.resource_name == "delete_reservation" and ext_id == f"RESE-REC-{res_created_timeout.id}":
            return type("Res", (), {"data": {"deleted": True}})()
        return real_exec(db, ctx, cid, payload, **kwargs)

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_creation_lookup_exec):
        comp = client.post(f"/api/v1/workflows/executions/{exec_id}/compensate", headers=headers)
        assert comp.status_code == 200, comp.text

    body = comp.json()
    assert body["status"] == "compensated"
    rc = body["context_payload"]["reservation_compensations"]
    assert rc[str(res_created_timeout.id)]["last_reconciliation_result"] == "creation_confirmed"
    assert rc[str(res_created_timeout.id)]["compensation_state"] == "completed"
    assert rc[str(res_absent_timeout.id)]["last_reconciliation_result"] == "creation_absent"
    assert rc[str(res_absent_timeout.id)]["compensation_state"] == "not_required"
    assert rc[str(res_confirmed.id)]["compensation_state"] == "completed"

    # 6: Uncertain creation when provider lookup is unavailable preserves local hold and requires human intervention
    headers2, conn2_id, _loc2, wf2 = _start_three_line_workflow(client, test_provider_url)
    org2_id = uuid.UUID(headers2["X-Organization-ID"])
    exec2_id = uuid.UUID(wf2["id"])
    with session_factory() as db:
        res2 = db.execute(
            select(Reservation).where(Reservation.workflow_execution_id == exec2_id).order_by(Reservation.id.asc())
        ).scalars().first()
        assert res2 is not None
        res2.status = "uncertain"
        res2.external_reservation_ref = None
        ex2 = db.get(WorkflowExecution, exec2_id)
        assert ex2 is not None
        cfg2 = dict(ex2.context_payload or {})
        cfg2["reservation_reconcile_resource_name"] = "nonexistent_lookup_resource"
        new_lps2 = []
        for raw_lp in cfg2["line_reservations"]:
            lp = dict(raw_lp)
            if lp["reservation_id"] == str(res2.id):
                lp["status"] = "uncertain"
                lp["external_reservation_ref"] = None
            new_lps2.append(lp)
        cfg2["line_reservations"] = new_lps2
        ex2.context_payload = cfg2
        db.commit()

    r6 = client.post(f"/api/v1/workflows/executions/{exec2_id}/compensate", headers=headers2)
    assert r6.status_code == 200, r6.text
    b6 = r6.json()
    assert b6["status"] == "needs_human_intervention"
    assert b6["context_payload"]["reservation_compensations"][str(res2.id)]["compensation_state"] == "needs_human_intervention"
    with session_factory() as db:
        bal2 = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == org2_id,
                InventoryBalance.product_id == res2.product_id,
            )
        ).scalar_one()
        assert bal2.reserved_qty == res2.quantity


def test_7_8_9_11_crash_recovery_points_and_concurrent_compensation_safety(
    client: TestClient, test_provider_url: str
) -> None:
    headers, _conn_id, _loc_id, wf = _start_three_line_workflow(client, test_provider_url)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    exec_id = uuid.UUID(wf["id"])
    session_factory = get_session_factory()

    with session_factory() as db:
        rows = list(
            db.execute(
                select(Reservation)
                .where(Reservation.workflow_execution_id == exec_id, Reservation.organization_id == org_id)
                .order_by(Reservation.id.asc())
            )
            .scalars()
            .all()
        )
    res_a, res_b, res_c = rows
    ext_a = res_a.external_reservation_ref
    ext_b = res_b.external_reservation_ref
    assert ext_a and ext_b

    # 7: Simulate crash AFTER external DELETE succeeded for A, BEFORE external_released marker committed (stale pending)
    assert (
        httpx.delete(
            f"{test_provider_url}/api/reservations/{ext_a}",
            headers={"X-API-Key": "test-api-key-valid"},
            timeout=5.0,
        ).status_code
        == 200
    )
    # 8: Simulate crash AFTER external_released marker committed for B, BEFORE local inventory finalization
    assert (
        httpx.delete(
            f"{test_provider_url}/api/reservations/{ext_b}",
            headers={"X-API-Key": "test-api-key-valid"},
            timeout=5.0,
        ).status_code
        == 200
    )
    stale_ts = (utcnow() - timedelta(seconds=60)).isoformat()
    with session_factory() as db:
        ex = db.get(WorkflowExecution, exec_id)
        assert ex is not None
        cfg = dict(ex.context_payload or {})
        cfg["reservation_compensations"] = {
            str(res_a.id): {
                "compensation_state": "pending",
                "compensation_started_at": stale_ts,
                "external_reservation_ref": ext_a,
            },
            str(res_b.id): {
                "compensation_state": "external_released",
                "external_released_at": stale_ts,
                "external_reservation_ref": ext_b,
            },
        }
        ex.context_payload = cfg
        db.commit()

    # 11: 4 concurrent callers invoke compensate_workflow on the same multi-line workflow!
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
                return compensate_workflow(db, ctx, exec_id).status
            except RCHError as exc:
                return f"error:{exc.code}"

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_run_comp, [0, 1, 2, 3]))

    assert all(r in ("compensated", "error:compensation_in_progress") for r in results), results
    assert "compensated" in results

    with session_factory() as db:
        for r in rows:
            rels = db.execute(
                select(StockMovement).where(
                    StockMovement.organization_id == org_id,
                    StockMovement.movement_type == "release",
                    StockMovement.reference_type == "reservation",
                    StockMovement.reference_id == str(r.id),
                )
            ).scalars().all()
            assert len(rels) == 1


def test_9_13_crash_during_local_finalization_and_underflow_protection(
    client: TestClient, test_provider_url: str
) -> None:
    # 9: Crash during local finalization (missing balance on one line), then balance restored -> retry finalizes without re-firing DELETE
    headers, _conn_id, loc_id, wf = _start_three_line_workflow(client, test_provider_url)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    exec_id = uuid.UUID(wf["id"])
    session_factory = get_session_factory()

    with session_factory() as db:
        rows = list(
            db.execute(
                select(Reservation)
                .where(Reservation.workflow_execution_id == exec_id, Reservation.organization_id == org_id)
                .order_by(Reservation.id.asc())
            )
            .scalars()
            .all()
        )
        res_a, res_b, res_c = rows
        # Temporarily delete balance for res_c to simulate Stage 3 finalization failure after external DELETE
        bal_c = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == org_id,
                InventoryBalance.product_id == res_c.product_id,
                InventoryBalance.location_id == res_c.location_id,
            )
        ).scalar_one()
        c_on_hand = bal_c.on_hand_qty
        c_reserved = bal_c.reserved_qty
        c_avail = bal_c.available_qty
        db.delete(bal_c)
        db.commit()

    r_fail = client.post(f"/api/v1/workflows/executions/{exec_id}/compensate", headers=headers)
    assert r_fail.status_code == 200
    assert r_fail.json()["status"] == "needs_human_intervention"
    rc = r_fail.json()["context_payload"]["reservation_compensations"]
    assert rc[str(res_a.id)]["compensation_state"] == "completed"
    assert rc[str(res_b.id)]["compensation_state"] == "completed"
    assert rc[str(res_c.id)]["compensation_state"] == "needs_human_intervention"

    # 13: Now restore C's balance with reserved_qty < res_c.quantity -> underflow guard blocks negative clamping!
    with session_factory() as db:
        db.add(
            InventoryBalance(
                organization_id=org_id,
                product_id=res_c.product_id,
                location_id=uuid.UUID(loc_id),
                on_hand_qty=c_on_hand,
                reserved_qty=Decimal("1.0000"),
                available_qty=c_on_hand - Decimal("1.0000"),
            )
        )
        # Mark C as external_released so Stage 3 attempts local finalization
        ex = db.get(WorkflowExecution, exec_id)
        assert ex is not None
        cfg = dict(ex.context_payload or {})
        cfg["reservation_compensations"][str(res_c.id)]["compensation_state"] = "external_released"
        ex.context_payload = cfg
        db.commit()

    r_under = client.post(f"/api/v1/workflows/executions/{exec_id}/reconcile", headers=headers)
    assert r_under.status_code == 200
    assert r_under.json()["status"] == "needs_human_intervention"
    with session_factory() as db:
        bal_check = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == org_id,
                InventoryBalance.product_id == res_c.product_id,
            )
        ).scalar_one()
        assert bal_check.reserved_qty == Decimal("1.0000")

    # Fix reserved_qty and finalize cleanly without re-firing DELETE
    with session_factory() as db:
        bal_fix = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == org_id,
                InventoryBalance.product_id == res_c.product_id,
            )
        ).scalar_one()
        bal_fix.reserved_qty = c_reserved
        bal_fix.available_qty = c_avail
        ex = db.get(WorkflowExecution, exec_id)
        assert ex is not None
        cfg = dict(ex.context_payload or {})
        cfg["reservation_compensations"][str(res_c.id)]["compensation_state"] = "external_released"
        ex.context_payload = cfg
        db.commit()

    called_final: list[str] = []

    def _spy_final(db, ctx, cid, payload, **kwargs):
        called_final.append(payload.resource_name)
        return real_exec(db, ctx, cid, payload, **kwargs)

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_spy_final):
        r_ok = client.post(f"/api/v1/workflows/executions/{exec_id}/reconcile", headers=headers)
        assert r_ok.status_code == 200
        assert r_ok.json()["status"] == "compensated"
    assert called_final == []
