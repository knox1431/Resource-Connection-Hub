from __future__ import annotations

import json
import uuid

import pika
from fastapi.testclient import TestClient

from app.core.database import get_session_factory
from app.scheduler import run_scheduler_tick
from app.worker import process_message
from app.modules.sync_engine.service import enqueue_sync_event
from tests.test_module3_auth_manager import _create_conn_and_active_def


def test_worker_tenant_validation_and_scheduler_outbox_dispatch(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Worker Test Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])

    from tests.conftest import ensure_test_field_mapping

    db = get_session_factory()()
    try:
        ensure_test_field_mapping(
            db,
            organization_id=org_id,
            connection_id=conn_id,
            external_resource="customers",
            canonical_entity_type="customer",
        )
        ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_id),
            sync_run_id=None,
            source_mode="scheduled_poll",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="CUST-WORKER-1",
            dedup_key="worker-evt-1",
            payload={"ext_id": "CUST-WORKER-1", "name": "Worker Processed Co"},
        )
        db.commit()
        ev_id = ev.id
    finally:
        db.close()

    # 1. Scheduler dispatches pending transactional outbox event to RabbitMQ
    tick_stats = run_scheduler_tick()
    assert tick_stats["outbox_dispatched"] >= 1

    # 2. Worker rejects messages missing organization_id header (returns False -> DLQ)
    bad_no_org = process_message(
        json.dumps({"type": "sync.event.process", "organization_id": str(org_id)}).encode(),
        pika.BasicProperties(correlation_id="corr-1", headers={}),
    )
    assert bad_no_org is False

    # 3. Worker rejects cross-tenant mismatch between header and payload
    bad_mismatch = process_message(
        json.dumps({"type": "sync.event.process", "organization_id": str(uuid.uuid4())}).encode(),
        pika.BasicProperties(correlation_id="corr-2", headers={"organization_id": str(org_id)}),
    )
    assert bad_mismatch is False

    # 4. Worker processes valid tenant-scoped sync event end-to-end
    ok = process_message(
        json.dumps(
            {
                "type": "sync.event.process",
                "organization_id": str(org_id),
                "sync_event_id": str(ev_id),
            }
        ).encode(),
        pika.BasicProperties(correlation_id="corr-3", headers={"organization_id": str(org_id)}),
    )
    assert ok is True

    customers = client.get("/api/v1/canonical/customers", headers=headers).json()
    assert any(c["name"] == "Worker Processed Co" for c in customers)


def test_complete_openapi_contract_exports_all_core_modules(client: TestClient) -> None:
    resp = client.get("/openapi.json")
    assert resp.status_code == 200
    spec = resp.json()
    paths = spec["paths"]
    expected_paths = [
        "/health",
        "/api/v1/overview",
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/audit-events",
        "/api/v1/connectors",
        "/api/v1/connections",
        "/api/v1/connections/{connection_id}/definitions",
        "/api/v1/connections/{connection_id}/definitions/import-openapi",
        "/api/v1/connections/{connection_id}/execute",
        "/api/v1/connections/{connection_id}/credentials",
        "/api/v1/connections/{connection_id}/oauth/authorize",
        "/api/v1/connections/{connection_id}/oauth/callback",
        "/api/v1/connections/{connection_id}/credentials/refresh",
        "/api/v1/connections/{connection_id}/credentials/revoke",
        "/api/v1/connections/{connection_id}/health-check",
        "/api/v1/connections/{connection_id}/discover",
        "/api/v1/connections/{connection_id}/capabilities",
        "/api/v1/canonical/customers",
        "/api/v1/canonical/sales-orders",
        "/api/v1/canonical/external-links",
        "/api/v1/governance/policies",
        "/api/v1/governance/export",
        "/api/v1/mappings/suggest",
        "/api/v1/mappings",
        "/api/v1/webhooks/{connection_id}",
        "/api/v1/sync/runs",
        "/api/v1/sync/events",
        "/api/v1/sync/events/{event_id}/replay",
        "/api/v1/ownership/policies",
        "/api/v1/ownership/conflicts",
        "/api/v1/workflows/order-to-procurement",
        "/api/v1/workflows/executions",
        "/api/v1/workflows/executions/{execution_id}/approve",
        "/api/v1/workflows/executions/{execution_id}/reconcile",
        "/api/v1/workflows/executions/{execution_id}/compensate",
    ]
    for path in expected_paths:
        assert path in paths, f"Missing expected OpenAPI contract path: {path}"
