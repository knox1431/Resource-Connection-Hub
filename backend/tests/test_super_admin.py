"""Phase 4: Platform Super Admin Authorization, Live Health, Heartbeats & Tenant Management Tests."""
from __future__ import annotations

import uuid
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory
from app.core.messaging import publish_process_heartbeat, read_process_heartbeats
from app.modules.audit.models import AuditEvent
from scripts.provision_platform_admin import provision_platform_admin
from tests.conftest import auth_headers, register_tenant


def test_tenant_users_cannot_access_super_admin_or_self_elevate(client: TestClient):
    tenant = register_tenant(client, org_name="Ordinary Tenant", email="owner@ordinary.com")
    headers = auth_headers(tenant["access_token"])

    assert tenant["user"]["is_platform_admin"] is False

    for path in (
        "/api/v1/super-admin/overview",
        "/api/v1/super-admin/health",
        "/api/v1/super-admin/tenants",
        "/api/v1/super-admin/activity",
        "/api/v1/super-admin/integrations",
        "/api/v1/super-admin/synchronization",
        "/api/v1/super-admin/workflows",
        "/api/v1/super-admin/alerts",
    ):
        resp = client.get(path, headers=headers)
        assert resp.status_code == 401, f"Expected 401 on {path} with tenant-audience token, got {resp.status_code}"

    sa_login_attempt = client.post(
        "/api/v1/super-admin/auth/login",
        json={"email": "owner@ordinary.com", "password": "Password123!"},
    )
    assert sa_login_attempt.status_code in {401, 403}


def test_platform_admin_provisioning_overview_tenant_suspend_and_audit(client: TestClient):
    t1 = register_tenant(client, org_name="Target Tenant", email="target@tenant.com")
    h_t1 = auth_headers(t1["access_token"])

    # Create a canonical product in Target Tenant to verify suspension preserves tenant data
    prod = client.post(
        "/api/v1/canonical/products",
        headers=h_t1,
        json={"sku": "SA-SKU-1", "name": "Retained Product", "uom": "ea", "unit_cost": "10.00", "currency": "USD"},
    )
    assert prod.status_code == 201
    org_id = prod.json()["organization_id"]

    # Provision platform admin via CLI helper (no hardcoded credentials in app code)
    admin_email = f"super_{uuid.uuid4().hex[:6]}@oswarteck.com"
    admin_pw = "OswarPlatform#2026"
    provision_platform_admin(email=admin_email, password=admin_pw, full_name="OSWAR Platform Admin")

    login_resp = client.post(
        "/api/v1/super-admin/auth/login",
        json={"email": admin_email, "password": admin_pw},
    )
    assert login_resp.status_code == 200, login_resp.text
    assert login_resp.json()["user"]["is_platform_admin"] is True
    h_sa = auth_headers(login_resp.json()["access_token"])

    # Overview & Tenants
    ov_resp = client.get("/api/v1/super-admin/overview", headers=h_sa)
    assert ov_resp.status_code == 200, ov_resp.text
    ov = ov_resp.json()
    assert ov["tenants"]["total"] >= 1
    assert ov["tenants"]["active"] >= 1

    tenants_resp = client.get("/api/v1/super-admin/tenants", headers=h_sa)
    assert tenants_resp.status_code == 200
    assert any(t["id"] == org_id for t in tenants_resp.json())

    detail_resp = client.get(f"/api/v1/super-admin/tenants/{org_id}", headers=h_sa)
    assert detail_resp.status_code == 200
    assert detail_resp.json()["tenant"]["id"] == org_id

    # Suspend Target Tenant -> Target Tenant user blocked (403)
    susp_resp = client.post(f"/api/v1/super-admin/tenants/{org_id}/suspend", headers=h_sa)
    assert susp_resp.status_code == 200
    assert susp_resp.json()["is_active"] is False
    assert susp_resp.json()["status"] == "suspended"

    blocked = client.get("/api/v1/canonical/products", headers=h_t1)
    assert blocked.status_code == 403

    # Reactivate Target Tenant -> Target Tenant user access & data intact!
    act_resp = client.post(f"/api/v1/super-admin/tenants/{org_id}/activate", headers=h_sa)
    assert act_resp.status_code == 200
    assert act_resp.json()["is_active"] is True
    assert act_resp.json()["status"] == "active"

    restored = client.get("/api/v1/canonical/products", headers=h_t1)
    assert restored.status_code == 200
    assert any(p["sku"] == "SA-SKU-1" for p in restored.json())

    # Verify AuditEvents for both suspend and activate
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        ops = db.execute(
            select(AuditEvent.operation).where(AuditEvent.organization_id == uuid.UUID(org_id))
        ).scalars().all()
        assert "super_admin.tenant.suspended" in ops
        assert "super_admin.tenant.activated" in ops


def test_live_health_heartbeats_and_degraded_states(client: TestClient):
    admin_email = f"health_{uuid.uuid4().hex[:6]}@oswarteck.com"
    provision_platform_admin(email=admin_email, password="OswarHealth#2026")
    token = client.post("/api/v1/super-admin/auth/login", json={"email": admin_email, "password": "OswarHealth#2026"}).json()["access_token"]
    h_sa = auth_headers(token)

    # 1. Active worker & scheduler heartbeats reported as healthy
    with (
        patch("app.modules.super_admin.service.check_redis_health", return_value=(True, "ok")),
        patch("app.modules.super_admin.service.check_rabbitmq_health", return_value=(True, "ok")),
        patch(
            "app.modules.super_admin.service.read_process_heartbeats",
            side_effect=lambda role: (True, [{"role": role, "instance_id": f"{role}-1", "ttl_remaining_seconds": 25}]),
        ),
    ):
        resp = client.get("/api/v1/super-admin/health", headers=h_sa)
    assert resp.status_code == 200
    svcs = {s["service"]: s for s in resp.json()["services"]}
    assert svcs["postgresql"]["status"] == "healthy"
    assert svcs["redis"]["status"] == "healthy"
    assert svcs["rabbitmq"]["status"] == "healthy"
    assert svcs["workers"]["status"] == "healthy"
    assert svcs["scheduler"]["status"] == "healthy"

    # 2. Stale/missing worker & scheduler heartbeats reported as unavailable
    with (
        patch("app.modules.super_admin.service.check_redis_health", return_value=(True, "ok")),
        patch("app.modules.super_admin.service.check_rabbitmq_health", return_value=(False, "conn refused")),
        patch("app.modules.super_admin.service.read_process_heartbeats", return_value=(True, [])),
    ):
        resp2 = client.get("/api/v1/super-admin/health", headers=h_sa)
    assert resp2.status_code == 200
    svcs2 = {s["service"]: s for s in resp2.json()["services"]}
    assert svcs2["rabbitmq"]["status"] == "unavailable"
    assert svcs2["workers"]["status"] == "unavailable"
    assert svcs2["scheduler"]["status"] == "unavailable"
    assert resp2.json()["overall_status"] == "degraded"

    # 3. Redis unavailable -> workers/scheduler reported as unknown (not fake healthy!)
    with (
        patch("app.modules.super_admin.service.check_redis_health", return_value=(False, "redis down")),
        patch("app.modules.super_admin.service.check_rabbitmq_health", return_value=(True, "ok")),
    ):
        resp3 = client.get("/api/v1/super-admin/health", headers=h_sa)
    assert resp3.status_code == 200
    svcs3 = {s["service"]: s for s in resp3.json()["services"]}
    assert svcs3["redis"]["status"] == "unavailable"
    assert svcs3["workers"]["status"] == "unknown"
    assert svcs3["scheduler"]["status"] == "unknown"


def test_redis_heartbeat_helper_roundtrip():
    fake_store: dict[str, str] = {}

    class _FakeRedis:
        def set(self, k, v, ex=None):
            fake_store[k] = v

        def scan_iter(self, match="*"):
            prefix = match.rstrip("*")
            return [k for k in fake_store if k.startswith(prefix)]

        def get(self, k):
            return fake_store.get(k)

        def ttl(self, k):
            return 28

    with patch("app.core.messaging.get_redis_client", return_value=_FakeRedis()):
        assert publish_process_heartbeat("worker", "w-test-1", ttl_seconds=30) is True
        ok, items = read_process_heartbeats("worker")
        assert ok is True
        assert len(items) == 1
        assert items[0]["instance_id"] == "w-test-1"
        assert items[0]["ttl_remaining_seconds"] == 28


def test_public_readiness_redacts_dependency_diagnostics(client: TestClient):
    with patch("app.main.check_redis_health", return_value=(False, "internal diagnostic marker")):
        response = client.get("/health")
    assert response.status_code == 503
    assert response.json()["status"] == "degraded"
    assert response.json()["services"]["redis"] == {"ok": False, "detail": "unavailable"}
    assert "internal diagnostic marker" not in response.text


def test_platform_incident_review_is_audited_and_leaves_sync_event_intact(client, test_provider_url):
    from app.modules.sync_engine.models import SyncEvent
    from tests.test_module3_auth_manager import _create_conn_and_active_def

    tenant_headers, connection_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Incident Fixture"
    )
    org_id = uuid.UUID(tenant_headers["X-Organization-ID"])
    with get_session_factory()() as db:
        event = SyncEvent(
            organization_id=org_id, connection_id=uuid.UUID(connection_id),
            source_mode="manual", dedup_key="incident-fixture", external_resource="customers",
            canonical_entity_type="customer", external_record_id="fixture-1",
            payload_hash="fixture", status="dead_lettered", correlation_id="fixture-correlation",
        )
        db.add(event)
        db.commit()
        event_id = event.id

    endpoint = f"/api/v1/super-admin/alerts/{event_id}/acknowledge"
    assert client.post(endpoint, headers=tenant_headers).status_code == 401

    admin_email = "incident-admin@example.com"
    admin_password = "FixtureIncidentAdmin!2026"
    provision_platform_admin(email=admin_email, password=admin_password)
    response = client.post("/api/v1/super-admin/auth/login", json={
        "email": admin_email, "password": admin_password,
    })
    headers = auth_headers(response.json()["access_token"])
    assert client.post(endpoint, headers=headers).json()["status"] == "acknowledged"
    rows = client.get("/api/v1/super-admin/alerts", headers=headers).json()
    assert rows[0]["status"] == "acknowledged"
    assert rows[0]["event_status"] == "dead_lettered"
    activity = client.get("/api/v1/super-admin/activity?result=success&limit=10", headers=headers).json()
    assert any(row["operation"] == "platform.incident.acknowledge" and row["resource_id"] == str(event_id)
               and row["correlation_id"] for row in activity)
