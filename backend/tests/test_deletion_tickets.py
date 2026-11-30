"""Phase 5: Data Deletion Request Tickets, Scoped Execution, Security & Audit Tests."""
from __future__ import annotations

import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory
from app.modules.audit.models import AuditEvent
from app.modules.governance.models import DataAccessLog, DeletionRequest
from scripts.provision_platform_admin import provision_platform_admin
from tests.conftest import auth_headers, register_tenant


def _platform_admin_headers(client: TestClient) -> dict[str, str]:
    email = f"del_admin_{uuid.uuid4().hex[:6]}@oswarteck.com"
    pw = "OswarDeletion#2026"
    provision_platform_admin(email=email, password=pw)
    tok = client.post("/api/v1/super-admin/auth/login", json={"email": email, "password": pw}).json()["access_token"]
    return auth_headers(tok)


def test_deletion_ticket_isolation_rejection_and_duplicate_guard(client: TestClient):
    t1 = register_tenant(client, org_name="Del Org A", email="del_a@example.com")
    t2 = register_tenant(client, org_name="Del Org B", email="del_b@example.com")
    h1 = auth_headers(t1["access_token"])
    h2 = auth_headers(t2["access_token"])
    h_sa = _platform_admin_headers(client)

    cust_a = client.post(
        "/api/v1/canonical/customers",
        headers=h1,
        json={"customer_code": "DEL-C1", "name": "Keep Me", "currency": "USD"},
    ).json()

    # Tenant A submits deletion request
    sub_resp = client.post(
        "/api/v1/governance/deletion-requests",
        headers=h1,
        json={
            "scope_type": "entity",
            "entity_type": "customer",
            "entity_id": cust_a["id"],
            "reason": "Customer requested erasure",
        },
    )
    assert sub_resp.status_code == 201, sub_resp.text
    ticket = sub_resp.json()
    assert ticket["status"] == "pending"
    assert ticket["ticket_reference"].startswith("DEL-")

    # Tenant B cannot view Tenant A's ticket
    assert client.get(f"/api/v1/governance/deletion-requests/{ticket['id']}", headers=h2).status_code == 404
    assert not any(r["id"] == ticket["id"] for r in client.get("/api/v1/governance/deletion-requests", headers=h2).json())

    # Tenant A admin cannot self-approve via Super Admin endpoint (401 audience mismatch)
    assert (
        client.post(f"/api/v1/super-admin/deletion-requests/{ticket['id']}/approve", headers=h1).status_code
        == 401
    )

    # Super Admin rejects ticket -> data is NOT deleted
    rej_resp = client.post(
        f"/api/v1/super-admin/deletion-requests/{ticket['id']}/reject",
        headers=h_sa,
        json={"reason": "Legal hold active"},
    )
    assert rej_resp.status_code == 200
    assert rej_resp.json()["status"] == "rejected"
    assert any(c["id"] == cust_a["id"] for c in client.get("/api/v1/canonical/customers", headers=h1).json())

    # Duplicate approval/rejection on non-pending ticket -> 409 Conflict
    dup_resp = client.post(
        f"/api/v1/super-admin/deletion-requests/{ticket['id']}/approve",
        headers=h_sa,
    )
    assert dup_resp.status_code == 409


def test_deletion_ticket_entity_and_tenant_canonical_execution_preserves_audit(client: TestClient):
    t1 = register_tenant(client, org_name="Exec Org A", email="exec_a@example.com")
    t2 = register_tenant(client, org_name="Exec Org B", email="exec_b@example.com")
    h1 = auth_headers(t1["access_token"])
    h2 = auth_headers(t2["access_token"])
    h_sa = _platform_admin_headers(client)

    c_a1 = client.post(
        "/api/v1/canonical/customers",
        headers=h1,
        json={"customer_code": "EA-1", "name": "Target Customer", "currency": "USD"},
    ).json()
    c_a2 = client.post(
        "/api/v1/canonical/customers",
        headers=h1,
        json={"customer_code": "EA-2", "name": "Other Customer A", "currency": "USD"},
    ).json()
    c_b1 = client.post(
        "/api/v1/canonical/customers",
        headers=h2,
        json={"customer_code": "EB-1", "name": "Tenant B Customer", "currency": "USD"},
    ).json()
    org_a_id = uuid.UUID(c_a1["organization_id"])

    # 1. Entity-scoped deletion deletes ONLY c_a1
    t_ent = client.post(
        "/api/v1/governance/deletion-requests",
        headers=h1,
        json={
            "scope_type": "entity",
            "entity_type": "customer",
            "entity_id": c_a1["id"],
            "reason": "Single customer erasure",
        },
    ).json()
    res_ent = client.post(
        f"/api/v1/super-admin/deletion-requests/{t_ent['id']}/approve",
        headers=h_sa,
        json={"review_notes": "Approved entity erasure"},
    )
    assert res_ent.status_code == 200, res_ent.text
    assert res_ent.json()["status"] == "resolved"
    assert res_ent.json()["execution_summary"]["canonical_records_deleted"] == 1
    assert res_ent.json()["execution_summary"]["audit_evidence_preserved"] is True

    remaining_a = [c["id"] for c in client.get("/api/v1/canonical/customers", headers=h1).json()]
    assert c_a1["id"] not in remaining_a
    assert c_a2["id"] in remaining_a

    # 2. Tenant canonical data deletion deletes remaining Tenant A data, leaves Tenant B untouched
    t_all = client.post(
        "/api/v1/governance/deletion-requests",
        headers=h1,
        json={"scope_type": "tenant_canonical_data", "reason": "Tenant offboarding canonical purge"},
    ).json()
    res_all = client.post(
        f"/api/v1/super-admin/deletion-requests/{t_all['id']}/approve",
        headers=h_sa,
    )
    assert res_all.status_code == 200, res_all.text
    assert res_all.json()["status"] == "resolved"
    assert client.get("/api/v1/canonical/customers", headers=h1).json() == []
    assert any(c["id"] == c_b1["id"] for c in client.get("/api/v1/canonical/customers", headers=h2).json())

    # AuditEvent and DataAccessLog survive deletion!
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        ops = db.execute(
            select(AuditEvent.operation).where(AuditEvent.organization_id == org_a_id)
        ).scalars().all()
        assert "governance.deletion_request.submitted" in ops
        assert "governance.deletion_request.resolved" in ops
        logs = db.execute(
            select(DataAccessLog).where(DataAccessLog.organization_id == org_a_id, DataAccessLog.action == "delete")
        ).scalars().all()
        assert len(logs) >= 2


def test_deletion_ticket_connection_scope_and_failure_retry(client: TestClient):
    t1 = register_tenant(client, org_name="Conn Del Org", email="conndel@example.com")
    h1 = auth_headers(t1["access_token"])
    h_sa = _platform_admin_headers(client)

    manifest = client.post(
        "/api/v1/connectors",
        headers=h1,
        json={
            "connector_key": "generic-rest",
            "provider_name": "Generic",
            "product_name": "Generic",
            "product_version": "1.0",
            "connector_version": "1.0.0",
            "category": "erp",
            "auth_methods": ["bearer_token"],
            "supported_resources": [{"name": "customers", "endpoint_path": "/api/customers", "operations": ["read", "list"]}],
            "supported_operations": ["read", "list"],
            "read_write_capabilities": {"customers": {"read": True, "write": False}},
            "pagination_capabilities": {"strategies": ["cursor"]},
            "webhook_capabilities": {"supported": False},
            "polling_capabilities": {"supported": True},
            "rate_limit_behavior": {"requests_per_minute": 60},
        },
    ).json()
    with patch("app.modules.integration_engine.service.validate_outbound_url", side_effect=lambda u, **kw: u):
        conn = client.post(
            "/api/v1/connections",
            headers=h1,
            json={
                "connector_manifest_id": manifest["id"],
                "name": "Conn To Delete",
                "base_url": "https://del.example.com",
                "auth_method": "bearer_token",
                "is_test_provider": False,
            },
        ).json()
    client.post(f"/api/v1/connections/{conn['id']}/credentials", headers=h1, json={"bearer_token": "tok"})

    ticket = client.post(
        "/api/v1/governance/deletion-requests",
        headers=h1,
        json={
            "scope_type": "connection",
            "connection_id": conn["id"],
            "reason": "Decommission external connector",
        },
    ).json()

    # Simulate failure on first execution, then safe retry
    with patch("app.modules.governance.service._execute_scoped_deletion", side_effect=RuntimeError("Transient lock error")):
        fail_res = client.post(f"/api/v1/super-admin/deletion-requests/{ticket['id']}/approve", headers=h_sa)
    assert fail_res.status_code == 200
    assert fail_res.json()["status"] == "failed"
    assert "Transient lock error" in (fail_res.json()["error_message"] or "")

    # Retry succeeds and deletes connection + credentials
    retry_res = client.post(f"/api/v1/super-admin/deletion-requests/{ticket['id']}/retry", headers=h_sa)
    assert retry_res.status_code == 200, retry_res.text
    assert retry_res.json()["status"] == "resolved"
    assert retry_res.json()["execution_summary"]["credentials_deleted"] == 1
    assert client.get(f"/api/v1/connections/{conn['id']}", headers=h1).status_code == 404
