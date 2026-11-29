from __future__ import annotations

import uuid
from decimal import Decimal
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory
from app.core.errors import RCHError
from app.modules.canonical_model.models import InventoryBalance, Reservation, StockMovement
from app.modules.integration_engine.models import IntegrationDefinition
from app.modules.integration_engine.service import execute_connection_request as real_exec
from app.modules.workflow_engine.models import WorkflowExecution
from app.modules.workflow_engine.service import _derive_workflow_comp_summary
from tests.test_phase4g2d_multiline_compensation import _start_three_line_workflow


def test_1_provider_supports_client_ref_lookup_and_lost_creation_response_compensates_cleanly(
    client: TestClient, test_provider_url: str
) -> None:
    """External creation succeeds on Local Test Provider, but 504 loses response.
    Compensation probes GET /api/reservations/{creation_idempotency_key}, finds real ext_id,
    and compensates it cleanly via DELETE!
    """
    headers, _conn_id, _loc_id, wf = _start_three_line_workflow(client, test_provider_url)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    exec_id = uuid.UUID(wf["id"])
    session_factory = get_session_factory()

    # Inject a real 504-after-commit scenario on Line 1 by clearing its local ext_ref while leaving
    # the real reservation on test_provider (which was created with Idempotency-Key = line_idem!)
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
        res1 = rows[0]
        real_ext1 = res1.external_reservation_ref
        assert real_ext1 is not None
        res1.status = "uncertain"
        res1.external_reservation_ref = None

        ex = db.get(WorkflowExecution, exec_id)
        assert ex is not None
        cfg = dict(ex.context_payload or {})
        new_lps = []
        for raw_lp in cfg["line_reservations"]:
            lp = dict(raw_lp)
            if lp["reservation_id"] == str(res1.id):
                lp["status"] = "uncertain"
                lp["external_reservation_ref"] = None
            new_lps.append(lp)
        cfg["line_reservations"] = new_lps
        ex.context_payload = cfg
        db.commit()

    called: list[tuple[str, str | None]] = []

    def _spy(db, ctx, cid, payload, **kwargs):
        called.append((payload.resource_name, (payload.path_params or {}).get("ext_id")))
        return real_exec(db, ctx, cid, payload, **kwargs)

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_spy):
        comp = client.post(f"/api/v1/workflows/executions/{exec_id}/compensate", headers=headers)
        assert comp.status_code == 200, comp.text

    body = comp.json()
    assert body["status"] == "compensated"
    rc1 = body["context_payload"]["reservation_compensations"][str(res1.id)]
    assert rc1["last_reconciliation_result"] == "creation_confirmed"
    assert rc1["external_reservation_ref"] == real_ext1
    assert rc1["compensation_state"] == "completed"
    # Verify real DELETE was issued with the recovered ext_id, and test_provider no longer has it
    assert ("delete_reservation", real_ext1) in called
    assert httpx.get(
        f"{test_provider_url}/api/reservations/{real_ext1}",
        headers={"X-API-Key": "test-api-key-valid"},
        timeout=5.0,
    ).status_code == 404


def test_2_provider_does_not_support_client_ref_lookup_preserves_hold_and_never_deletes(
    client: TestClient, test_provider_url: str
) -> None:
    """When supports_client_ref_lookup is False, creation uncertainty must NOT probe GET or DELETE
    and must preserve local hold with needs_human_intervention.
    """
    headers, conn_id, _loc_id, wf = _start_three_line_workflow(client, test_provider_url)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    exec_id = uuid.UUID(wf["id"])
    session_factory = get_session_factory()

    with session_factory() as db:
        defn = db.execute(
            select(IntegrationDefinition).where(
                IntegrationDefinition.connection_id == uuid.UUID(conn_id),
            )
        ).scalar_one()
        new_res = []
        for r in defn.resources:
            rd = dict(r)
            if rd.get("name") == "get_reservation":
                rd["supports_client_ref_lookup"] = False
            new_res.append(rd)
        defn.resources = new_res

        res1 = db.execute(
            select(Reservation).where(Reservation.workflow_execution_id == exec_id).order_by(Reservation.id.asc())
        ).scalars().first()
        assert res1 is not None
        res1.status = "uncertain"
        res1.external_reservation_ref = None
        ex = db.get(WorkflowExecution, exec_id)
        assert ex is not None
        cfg = dict(ex.context_payload or {})
        new_lps = []
        for raw_lp in cfg["line_reservations"]:
            lp = dict(raw_lp)
            if lp["reservation_id"] == str(res1.id):
                lp["status"] = "uncertain"
                lp["external_reservation_ref"] = None
            new_lps.append(lp)
        cfg["line_reservations"] = new_lps
        ex.context_payload = cfg
        db.commit()

    called: list[str] = []

    def _spy(db, ctx, cid, payload, **kwargs):
        called.append(payload.resource_name)
        return real_exec(db, ctx, cid, payload, **kwargs)

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_spy):
        comp = client.post(f"/api/v1/workflows/executions/{exec_id}/compensate", headers=headers)
        assert comp.status_code == 200, comp.text

    body = comp.json()
    assert body["status"] == "needs_human_intervention"
    rc1 = body["context_payload"]["reservation_compensations"][str(res1.id)]
    assert rc1["compensation_state"] == "needs_human_intervention"
    assert rc1["last_reconciliation_result"] == "creation_lookup_unsupported"
    # Only the 2 confirmed sibling lines were deleted; res1 was NEVER probed or deleted
    assert called == ["delete_reservation", "delete_reservation"]

    with session_factory() as db:
        bal1 = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == org_id,
                InventoryBalance.product_id == res1.product_id,
            )
        ).scalar_one()
        assert bal1.reserved_qty == res1.quantity


def test_3_4_authoritative_vs_ambiguous_404_during_creation_lookup(
    client: TestClient, test_provider_url: str
) -> None:
    """3: Authoritative 404 releases local hold safely without DELETE.
    4: Non-authoritative 404 (eventual consistency) preserves local hold & requires human intervention.
    """
    # 3: Authoritative 404 (test_provider)
    headers1, _conn1, _loc1, wf1 = _start_three_line_workflow(client, test_provider_url)
    org1_id = uuid.UUID(headers1["X-Organization-ID"])
    exec1_id = uuid.UUID(wf1["id"])
    session_factory = get_session_factory()

    with session_factory() as db:
        res1 = db.execute(
            select(Reservation).where(Reservation.workflow_execution_id == exec1_id).order_by(Reservation.id.asc())
        ).scalars().first()
        assert res1 is not None
        res1.status = "uncertain"
        res1.external_reservation_ref = None
        ex1 = db.get(WorkflowExecution, exec1_id)
        assert ex1 is not None
        cfg1 = dict(ex1.context_payload or {})
        new_lps1 = []
        for raw_lp in cfg1["line_reservations"]:
            lp = dict(raw_lp)
            if lp["reservation_id"] == str(res1.id):
                lp["status"] = "uncertain"
                lp["external_reservation_ref"] = None
                lp["idempotency_key"] = f"nonexistent-key-{uuid.uuid4().hex[:6]}"
            new_lps1.append(lp)
        cfg1["line_reservations"] = new_lps1
        ex1.context_payload = cfg1
        db.commit()

    r1 = client.post(f"/api/v1/workflows/executions/{exec1_id}/compensate", headers=headers1)
    assert r1.status_code == 200
    assert r1.json()["status"] == "compensated"
    assert r1.json()["context_payload"]["reservation_compensations"][str(res1.id)]["compensation_state"] == "not_required"
    with session_factory() as db:
        bal1 = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == org1_id,
                InventoryBalance.product_id == res1.product_id,
            )
        ).scalar_one()
        assert bal1.reserved_qty == Decimal("0.0000")

    # 4: Ambiguous 404 (authoritative_404_absence=False) -> preserves local hold!
    headers2, conn2_id, _loc2, wf2 = _start_three_line_workflow(client, test_provider_url)
    org2_id = uuid.UUID(headers2["X-Organization-ID"])
    exec2_id = uuid.UUID(wf2["id"])

    with session_factory() as db:
        defn2 = db.execute(
            select(IntegrationDefinition).where(
                IntegrationDefinition.connection_id == uuid.UUID(conn2_id),
            )
        ).scalar_one()
        new_res2 = []
        for r in defn2.resources:
            rd = dict(r)
            if rd.get("name") == "get_reservation":
                rd["supports_client_ref_lookup"] = True
                rd["authoritative_404_absence"] = False
            new_res2.append(rd)
        defn2.resources = new_res2

        res2 = db.execute(
            select(Reservation).where(Reservation.workflow_execution_id == exec2_id).order_by(Reservation.id.asc())
        ).scalars().first()
        assert res2 is not None
        res2.status = "uncertain"
        res2.external_reservation_ref = None
        ex2 = db.get(WorkflowExecution, exec2_id)
        assert ex2 is not None
        cfg2 = dict(ex2.context_payload or {})
        new_lps2 = []
        for raw_lp in cfg2["line_reservations"]:
            lp = dict(raw_lp)
            if lp["reservation_id"] == str(res2.id):
                lp["status"] = "uncertain"
                lp["external_reservation_ref"] = None
                lp["idempotency_key"] = f"ambiguous-404-{uuid.uuid4().hex[:6]}"
            new_lps2.append(lp)
        cfg2["line_reservations"] = new_lps2
        ex2.context_payload = cfg2
        db.commit()

    r2 = client.post(f"/api/v1/workflows/executions/{exec2_id}/compensate", headers=headers2)
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["status"] == "needs_human_intervention"
    rc2 = b2["context_payload"]["reservation_compensations"][str(res2.id)]
    assert rc2["compensation_state"] == "needs_human_intervention"
    assert rc2["last_reconciliation_result"] == "creation_404_ambiguous"

    with session_factory() as db:
        bal2 = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == org2_id,
                InventoryBalance.product_id == res2.product_id,
            )
        ).scalar_one()
        assert bal2.reserved_qty == res2.quantity
        assert (
            db.execute(
                select(StockMovement).where(
                    StockMovement.organization_id == org2_id,
                    StockMovement.movement_type == "release",
                    StockMovement.reference_id == str(res2.id),
                )
            ).scalar_one_or_none()
            is None
        )


def test_5_creation_lookup_timeout_preserves_hold_and_marks_uncertain(
    client: TestClient, test_provider_url: str
) -> None:
    headers, _conn_id, _loc_id, wf = _start_three_line_workflow(client, test_provider_url)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    exec_id = uuid.UUID(wf["id"])
    session_factory = get_session_factory()

    with session_factory() as db:
        res1 = db.execute(
            select(Reservation).where(Reservation.workflow_execution_id == exec_id).order_by(Reservation.id.asc())
        ).scalars().first()
        assert res1 is not None
        res1.status = "uncertain"
        res1.external_reservation_ref = None
        ex = db.get(WorkflowExecution, exec_id)
        assert ex is not None
        cfg = dict(ex.context_payload or {})
        new_lps = []
        for raw_lp in cfg["line_reservations"]:
            lp = dict(raw_lp)
            if lp["reservation_id"] == str(res1.id):
                lp["status"] = "uncertain"
                lp["external_reservation_ref"] = None
            new_lps.append(lp)
        cfg["line_reservations"] = new_lps
        ex.context_payload = cfg
        db.commit()

    def _timeout_lookup(db, ctx, cid, payload, **kwargs):
        if payload.resource_name == "get_reservation":
            raise RCHError(
                status_code=504,
                error_category="timeout",
                code="upstream_timeout",
                message="Creation lookup timed out",
                details={"upstream_status": 504},
            )
        return real_exec(db, ctx, cid, payload, **kwargs)

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_timeout_lookup):
        r = client.post(f"/api/v1/workflows/executions/{exec_id}/compensate", headers=headers)
        assert r.status_code == 200

    b = r.json()
    assert b["status"] == "uncertain_outcome"
    rc1 = b["context_payload"]["reservation_compensations"][str(res1.id)]
    assert rc1["compensation_state"] == "uncertain"
    assert rc1["last_reconciliation_result"] == "creation_lookup_failed"
    with session_factory() as db:
        bal1 = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == org_id,
                InventoryBalance.product_id == res1.product_id,
            )
        ).scalar_one()
        assert bal1.reserved_qty == res1.quantity


def test_6_mixed_state_precedence_and_repeated_reconciliation_preserves_human_intervention(
    client: TestClient, test_provider_url: str
) -> None:
    # Unit verification of all required precedence combinations
    assert _derive_workflow_comp_summary(
        {"a": {"compensation_state": "uncertain"}, "b": {"compensation_state": "needs_human_intervention"}}
    ) == ("needs_human_intervention", "needs_human_intervention")
    assert _derive_workflow_comp_summary(
        {"a": {"compensation_state": "completed"}, "b": {"compensation_state": "uncertain"}}
    ) == ("uncertain_outcome", "uncertain")
    assert _derive_workflow_comp_summary(
        {"a": {"compensation_state": "completed"}, "b": {"compensation_state": "pending"}}
    ) == ("compensation_in_progress", "pending")
    assert _derive_workflow_comp_summary(
        {"a": {"compensation_state": "completed"}, "b": {"compensation_state": "not_required"}}
    ) == ("compensated", "completed")
    assert _derive_workflow_comp_summary(
        {"a": {"compensation_state": "completed"}, "b": {"compensation_state": "needs_human_intervention"}}
    ) == ("needs_human_intervention", "needs_human_intervention")

    # End-to-end API verification: repeated reconciliation never downgrades/erases needs_human_intervention
    headers, _conn_id, _loc_id, wf = _start_three_line_workflow(client, test_provider_url)
    exec_id = uuid.UUID(wf["id"])
    session_factory = get_session_factory()
    with session_factory() as db:
        rows = list(
            db.execute(
                select(Reservation).where(Reservation.workflow_execution_id == exec_id).order_by(Reservation.id.asc())
            )
            .scalars()
            .all()
        )
    res_a, res_b, res_c = rows
    ext_b = res_b.external_reservation_ref
    ext_c = res_c.external_reservation_ref

    b_timed_out_once = False

    def _mixed_exec(db, ctx, cid, payload, **kwargs):
        nonlocal b_timed_out_once
        ext_id = (payload.path_params or {}).get("ext_id")
        if payload.resource_name == "delete_reservation" and ext_id == ext_b and not b_timed_out_once:
            b_timed_out_once = True
            raise RCHError(
                status_code=504,
                error_category="timeout",
                code="upstream_timeout",
                message="B timed out",
                details={"upstream_status": 504},
            )
        if payload.resource_name == "delete_reservation" and ext_id == ext_c:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="provider_rejected_delete",
                message="C requires manual intervention",
            )
        return real_exec(db, ctx, cid, payload, **kwargs)

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_mixed_exec):
        r1 = client.post(f"/api/v1/workflows/executions/{exec_id}/compensate", headers=headers)
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["status"] == "needs_human_intervention"
        assert b1["context_payload"]["reservation_compensations"][str(res_a.id)]["compensation_state"] == "completed"
        assert b1["context_payload"]["reservation_compensations"][str(res_b.id)]["compensation_state"] == "uncertain"
        assert b1["context_payload"]["reservation_compensations"][str(res_c.id)]["compensation_state"] == "needs_human_intervention"

        # Repeated reconcile when C still fails: workflow remains needs_human_intervention (not downgraded!)
        r2 = client.post(f"/api/v1/workflows/executions/{exec_id}/reconcile", headers=headers)
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["status"] == "needs_human_intervention"
        assert b2["context_payload"]["reservation_compensations"][str(res_b.id)]["compensation_state"] == "completed"
        assert b2["context_payload"]["reservation_compensations"][str(res_c.id)]["compensation_state"] == "needs_human_intervention"
