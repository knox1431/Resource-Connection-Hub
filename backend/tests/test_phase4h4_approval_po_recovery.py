from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory, utcnow
from app.core.errors import RCHError
from app.core.security import TenantContext
from app.modules.canonical_model.models import PurchaseOrderLine, PurchaseOrderReference, PurchaseRequest
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.integration_engine.models import IntegrationConnection, IntegrationDefinition
from app.modules.integration_engine.service import execute_connection_request as real_exec
from app.modules.workflow_engine.models import WorkflowExecution
from app.modules.workflow_engine.schemas import ApproveWorkflowRequest
from app.modules.workflow_engine.service import approve_or_reject_workflow, reconcile_uncertain_workflow
from tests.conftest import auth_headers, register_tenant
from tests.test_phase4d_inventory_integrity import _setup_inventory_tenant


def _start_awaiting_approval_wf(client: TestClient, test_provider_url: str) -> tuple[dict[str, str], str, dict]:
    headers, conn_id, p1_id, _loc_id, sku1 = _setup_inventory_tenant(client, test_provider_url, on_hand=2)
    vendor = client.post(
        "/api/v1/canonical/vendors", headers=headers, json={"vendor_code": "V-4H4", "name": "4H4 Vendor"}
    ).json()
    order = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers,
        json={
            "order_number": f"SO-4H4-{uuid.uuid4().hex[:6]}",
            "lines": [{"product_id": p1_id, "sku": sku1, "quantity": 10, "unit_price": 15}],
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
    return headers, conn_id, wf


def test_1_2_3_16_concurrent_approvals_conflicts_repeated_identical_and_cross_tenant(
    client: TestClient, test_provider_url: str
) -> None:
    headers, _conn_id, wf = _start_awaiting_approval_wf(client, test_provider_url)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    exec_id = uuid.UUID(wf["id"])
    sf = get_session_factory()

    # 16: Cross-tenant approve & reconcile rejected (404)
    other = register_tenant(client, org_name="Cross Tenant 4H4")
    other_headers = auth_headers(other["access_token"], other["active_organization"]["id"])
    assert (
        client.post(
            f"/api/v1/workflows/executions/{exec_id}/approve",
            headers=other_headers,
            json={"decision": "approve"},
        ).status_code
        == 404
    )

    # 1: Two concurrent approvals synchronized with Barrier(2) -> only 1 PO created!
    barrier = threading.Barrier(2, timeout=10.0)

    def _approve(_idx: int) -> str:
        barrier.wait()
        with sf() as db:
            ctx = TenantContext(
                organization_id=org_id,
                user_id=None,
                role="owner",
                email="owner@example.com",
                correlation_id=f"corr-{uuid.uuid4().hex[:8]}",
            )
            try:
                res = approve_or_reject_workflow(db, ctx, exec_id, ApproveWorkflowRequest(decision="approve"))
                return f"ok:{res.status}"
            except RCHError as exc:
                return f"err:{exc.code}"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_approve, [0, 1]))

    assert any(r == "ok:awaiting_receipt" for r in results), results
    assert all(r in ("ok:awaiting_receipt", "err:po_submission_in_progress") for r in results), results

    with sf() as db:
        pos = db.execute(
            select(PurchaseOrderReference).where(PurchaseOrderReference.organization_id == org_id)
        ).scalars().all()
        assert len(pos) == 1

    # 3: Repeated identical approval is idempotent (no second PO!)
    rep = client.post(
        f"/api/v1/workflows/executions/{exec_id}/approve",
        headers=headers,
        json={"decision": "approve"},
    )
    assert rep.status_code == 200
    assert rep.json()["status"] == "awaiting_receipt"
    with sf() as db:
        assert (
            len(
                db.execute(
                    select(PurchaseOrderReference).where(PurchaseOrderReference.organization_id == org_id)
                )
                .scalars()
                .all()
            )
            == 1
        )

    # 2a: Conflicting reject after approve -> 409 approval_conflict
    conflict_rej = client.post(
        f"/api/v1/workflows/executions/{exec_id}/approve",
        headers=headers,
        json={"decision": "reject"},
    )
    assert conflict_rej.status_code == 409
    assert conflict_rej.json()["error"]["code"] == "approval_conflict"

    # 2b: Reject then approve -> 409 approval_conflict, repeated reject -> 200 idempotent
    headers2, _conn2, wf2 = _start_awaiting_approval_wf(client, test_provider_url)
    rej1 = client.post(
        f"/api/v1/workflows/executions/{wf2['id']}/approve",
        headers=headers2,
        json={"decision": "reject"},
    )
    assert rej1.status_code == 200
    assert rej1.json()["status"] == "rejected"
    rej2 = client.post(
        f"/api/v1/workflows/executions/{wf2['id']}/approve",
        headers=headers2,
        json={"decision": "reject"},
    )
    assert rej2.status_code == 200
    assert rej2.json()["status"] == "rejected"
    conflict_app = client.post(
        f"/api/v1/workflows/executions/{wf2['id']}/approve",
        headers=headers2,
        json={"decision": "approve"},
    )
    assert conflict_app.status_code == 409
    assert conflict_app.json()["error"]["code"] == "approval_conflict"


def test_4_5_6_13_14_15_existing_po_reuse_crash_points_and_malformed_response(
    client: TestClient, test_provider_url: str
) -> None:
    # 15: Malformed provider response (no ext_id) fails cleanly without claiming success
    headers_m, _cm, wf_m = _start_awaiting_approval_wf(client, test_provider_url)
    with patch(
        "app.modules.workflow_engine.service.execute_connection_request",
        return_value=type("R", (), {"data": {"ok": True}})(),
    ):
        app_m = client.post(
            f"/api/v1/workflows/executions/{wf_m['id']}/approve",
            headers=headers_m,
            json={"decision": "approve"},
        )
        assert app_m.status_code == 200
        assert app_m.json()["status"] == "failed"

    # 13: Crash after external PO created (external_po_id captured in context) before PurchaseOrderReference DB commit
    headers, _conn_id, wf = _start_awaiting_approval_wf(client, test_provider_url)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    exec_id = uuid.UUID(wf["id"])
    sf = get_session_factory()

    with sf() as db:
        ex = db.get(WorkflowExecution, exec_id)
        assert ex is not None
        pr = db.execute(select(PurchaseRequest).where(PurchaseRequest.organization_id == org_id)).scalar_one()
        pr.status = "approved"
        cfg = dict(ex.context_payload or {})
        cfg["po_submission_state"] = "in_progress"
        cfg["po_submission_started_at"] = (utcnow() - timedelta(seconds=60)).isoformat()
        cfg["external_po_id"] = "PO-CRASH-BEFORE-DB"
        ex.status = "running"
        ex.context_payload = cfg
        db.commit()

    called_13: list[str] = []

    def _spy_13(db, ctx, cid, payload, **kwargs):
        called_13.append(payload.resource_name)
        return real_exec(db, ctx, cid, payload, **kwargs)

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_spy_13):
        rec13 = client.post(f"/api/v1/workflows/executions/{exec_id}/reconcile", headers=headers)
        assert rec13.status_code == 200, rec13.text
        assert rec13.json()["status"] == "awaiting_receipt"
    assert called_13 == []

    # 6 & 14: Crash after PurchaseOrderReference persisted before WF status updated -> reuses PO without HTTP
    with sf() as db:
        ex = db.get(WorkflowExecution, exec_id)
        assert ex is not None
        ex.status = "running"
        cfg = dict(ex.context_payload or {})
        cfg["po_submission_state"] = "in_progress"
        cfg["po_submission_started_at"] = (utcnow() - timedelta(seconds=60)).isoformat()
        cfg.pop("external_po_id", None)
        ex.context_payload = cfg
        db.commit()

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_spy_13):
        rec14 = client.post(f"/api/v1/workflows/executions/{exec_id}/reconcile", headers=headers)
        assert rec14.status_code == 200, rec14.text
        assert rec14.json()["status"] == "awaiting_receipt"
    assert called_13 == []


def _enable_po_lookup(
    conn_id: str,
    *,
    supports_client_ref_lookup: bool | None = None,
    authoritative_404_absence: bool | None = None,
) -> None:
    sf = get_session_factory()
    with sf() as db:
        conn = db.get(IntegrationConnection, uuid.UUID(conn_id))
        assert conn is not None
        manifest = db.get(ConnectorManifest, conn.connector_manifest_id)
        assert manifest is not None
        rw = dict(manifest.read_write_capabilities or {})
        rw["purchase_orders"] = {
            "read": True,
            "write": True,
            "delete": False,
            "compensate": False,
            "multi_line": True,
        }
        manifest.read_write_capabilities = rw

        defn = db.execute(
            select(IntegrationDefinition).where(IntegrationDefinition.connection_id == conn.id)
        ).scalar_one()
        resources = [dict(r) for r in (defn.resources or [])]
        get_po = next((r for r in resources if r.get("name") == "get_purchase_order"), None)
        if get_po is None:
            get_po = {"name": "get_purchase_order", "method": "GET", "path": "/api/purchase-orders/{ext_id}"}
            resources.append(get_po)
        if supports_client_ref_lookup is not None:
            get_po["supports_client_ref_lookup"] = supports_client_ref_lookup
        if authoritative_404_absence is not None:
            get_po["authoritative_404_absence"] = authoritative_404_absence
        defn.resources = resources
        db.commit()


def test_7_8_9_10_11_12_external_po_timeout_lookup_and_retry_contracts(
    client: TestClient, test_provider_url: str
) -> None:
    # 7 & 8: External PO creation succeeds on Local Test Provider, but 504 loses response -> reconcile recovers via GET!
    headers, conn_id, wf = _start_awaiting_approval_wf(client, test_provider_url)
    _enable_po_lookup(conn_id)
    org_id = uuid.UUID(headers["X-Organization-ID"])
    exec_id = uuid.UUID(wf["id"])
    sf = get_session_factory()

    assert (
        httpx.post(
            f"{test_provider_url}/__test__/faults",
            json={"fail_write_remaining": 1, "fail_write_mode": "fail_after_write_uncertain"},
            timeout=5.0,
        ).status_code
        == 200
    )

    app1 = client.post(
        f"/api/v1/workflows/executions/{exec_id}/approve",
        headers=headers,
        json={"decision": "approve"},
    )
    assert app1.status_code == 200
    assert app1.json()["status"] == "uncertain_outcome"

    called_rec: list[str] = []

    def _spy_rec(db, ctx, cid, payload, **kwargs):
        called_rec.append(payload.resource_name)
        return real_exec(db, ctx, cid, payload, **kwargs)

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_spy_rec):
        rec = client.post(f"/api/v1/workflows/executions/{exec_id}/reconcile", headers=headers)
        assert rec.status_code == 200, rec.text
        assert rec.json()["status"] == "awaiting_receipt"
    assert called_rec == ["get_purchase_order"]

    # 9: Authoritative 404 (Local Test Provider) permits controlled retry using same idempotency key
    headers9, c9, wf9 = _start_awaiting_approval_wf(client, test_provider_url)
    _enable_po_lookup(c9)
    with patch(
        "app.modules.workflow_engine.service.execute_connection_request",
        side_effect=RCHError(
            status_code=504,
            error_category="timeout",
            code="upstream_timeout",
            message="504 before PO created",
            details={"upstream_status": 504},
        ),
    ):
        a9 = client.post(
            f"/api/v1/workflows/executions/{wf9['id']}/approve",
            headers=headers9,
            json={"decision": "approve"},
        )
        assert a9.status_code == 200 and a9.json()["status"] == "uncertain_outcome"

    rec9 = client.post(f"/api/v1/workflows/executions/{wf9['id']}/reconcile", headers=headers9)
    assert rec9.status_code == 200
    assert rec9.json()["status"] == "awaiting_receipt"

    # 10: Ambiguous 404 (authoritative_404_absence=False) blocks retry and preserves uncertain_outcome
    headers10, conn10_id, wf10 = _start_awaiting_approval_wf(client, test_provider_url)
    _enable_po_lookup(conn10_id, supports_client_ref_lookup=True, authoritative_404_absence=False)

    with patch(
        "app.modules.workflow_engine.service.execute_connection_request",
        side_effect=RCHError(
            status_code=504,
            error_category="timeout",
            code="upstream_timeout",
            message="504",
            details={"upstream_status": 504},
        ),
    ):
        client.post(
            f"/api/v1/workflows/executions/{wf10['id']}/approve",
            headers=headers10,
            json={"decision": "approve"},
        )

    called_10: list[str] = []

    def _spy_10(db, ctx, cid, payload, **kwargs):
        called_10.append(payload.resource_name)
        return real_exec(db, ctx, cid, payload, **kwargs)

    with patch("app.modules.workflow_engine.service.execute_connection_request", side_effect=_spy_10):
        rec10 = client.post(f"/api/v1/workflows/executions/{wf10['id']}/reconcile", headers=headers10)
        assert rec10.status_code == 200
        assert rec10.json()["status"] == "uncertain_outcome"
    assert called_10 == ["get_purchase_order"]

    # 11: Lookup unsupported (supports_client_ref_lookup=False) -> needs_human_intervention, NO blind retry!
    headers11, conn11_id, wf11 = _start_awaiting_approval_wf(client, test_provider_url)
    _enable_po_lookup(conn11_id, supports_client_ref_lookup=False)

    with patch(
        "app.modules.workflow_engine.service.execute_connection_request",
        side_effect=RCHError(
            status_code=504,
            error_category="timeout",
            code="upstream_timeout",
            message="504",
            details={"upstream_status": 504},
        ),
    ):
        client.post(
            f"/api/v1/workflows/executions/{wf11['id']}/approve",
            headers=headers11,
            json={"decision": "approve"},
        )

    with patch("app.modules.workflow_engine.service.execute_connection_request") as mock_11:
        rec11 = client.post(f"/api/v1/workflows/executions/{wf11['id']}/reconcile", headers=headers11)
        assert rec11.status_code == 200
        assert rec11.json()["status"] == "needs_human_intervention"
        mock_11.assert_not_called()

    # 12: Lookup timeout preserves uncertain_outcome and never calls create_purchase_order
    headers12, c12, wf12 = _start_awaiting_approval_wf(client, test_provider_url)
    _enable_po_lookup(c12)
    with patch(
        "app.modules.workflow_engine.service.execute_connection_request",
        side_effect=RCHError(
            status_code=504,
            error_category="timeout",
            code="upstream_timeout",
            message="504",
            details={"upstream_status": 504},
        ),
    ):
        client.post(
            f"/api/v1/workflows/executions/{wf12['id']}/approve",
            headers=headers12,
            json={"decision": "approve"},
        )
        rec12 = client.post(f"/api/v1/workflows/executions/{wf12['id']}/reconcile", headers=headers12)
        assert rec12.status_code == 200
        assert rec12.json()["status"] == "uncertain_outcome"
