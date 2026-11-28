from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from tests.test_module3_auth_manager import _create_conn_and_active_def


def test_source_of_truth_conflict_and_protected_inventory_overwrite_guard(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_ims_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Authoritative IMS"
    )
    # Create a second connection (non-authoritative ERP) in the same org
    manifests = client.get("/api/v1/connectors", headers=headers).json()
    conn_erp_id = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": manifests[0]["id"],
            "name": "Secondary ERP",
            "auth_method": "api_key",
            "base_url": test_provider_url,
        },
    ).json()["id"]

    # 1. Configure Authoritative Source policy for inventory_balance.on_hand_qty -> IMS
    pol = client.put(
        "/api/v1/ownership/policies",
        headers=headers,
        json={
            "entity_type": "inventory_balance",
            "field_name": "on_hand_qty",
            "strategy": "authoritative_source",
            "authoritative_connection_id": conn_ims_id,
        },
    )
    assert pol.status_code == 200, pol.text

    # Update from authoritative IMS is applied
    ok_eval = client.post(
        "/api/v1/ownership/evaluate",
        headers=headers,
        json={
            "entity_type": "inventory_balance",
            "entity_id": "INV-001",
            "field_name": "on_hand_qty",
            "existing_value": 10,
            "incoming_value": 14,
            "existing_source_connection_id": conn_ims_id,
            "incoming_source_connection_id": conn_ims_id,
        },
    )
    assert ok_eval.status_code == 200
    assert ok_eval.json()["decision"] == "apply_incoming"
    assert ok_eval.json()["resulting_value"] == 14

    # Update from NON-authoritative ERP MUST NOT silently overwrite -> queues manual conflict!
    conflict_eval = client.post(
        "/api/v1/ownership/evaluate",
        headers=headers,
        json={
            "entity_type": "inventory_balance",
            "entity_id": "INV-001",
            "field_name": "on_hand_qty",
            "existing_value": 14,
            "incoming_value": 999,
            "existing_source_connection_id": conn_ims_id,
            "incoming_source_connection_id": conn_erp_id,
        },
    )
    assert conflict_eval.status_code == 200
    body = conflict_eval.json()
    assert body["decision"] == "conflict_queued"
    assert body["resulting_value"] == 14  # Existing stock quantity preserved!
    assert body["protected_field"] is True
    conflict_id = body["conflict_id"]
    assert conflict_id is not None

    # 2. Safe-LWW MUST ALSO refuse silent overwrite on protected financial/order fields
    client.put(
        "/api/v1/ownership/policies",
        headers=headers,
        json={
            "entity_type": "sales_order",
            "field_name": "total_amount",
            "strategy": "safe_lww",
        },
    )
    now = datetime.now(timezone.utc)
    lww_blocked = client.post(
        "/api/v1/ownership/evaluate",
        headers=headers,
        json={
            "entity_type": "sales_order",
            "entity_id": "SO-1001",
            "field_name": "total_amount",
            "existing_value": 1882.50,
            "incoming_value": 500.00,
            "existing_updated_at": (now - timedelta(minutes=5)).isoformat(),
            "incoming_updated_at": now.isoformat(),
            "incoming_timestamp_reliable": True,
        },
    )
    assert lww_blocked.status_code == 200
    assert lww_blocked.json()["decision"] == "conflict_queued"
    assert lww_blocked.json()["resulting_value"] == 1882.50

    # 3. Safe-LWW works on non-protected fields when timestamps are reliable
    client.put(
        "/api/v1/ownership/policies",
        headers=headers,
        json={
            "entity_type": "customer",
            "field_name": "name",
            "strategy": "safe_lww",
        },
    )
    lww_ok = client.post(
        "/api/v1/ownership/evaluate",
        headers=headers,
        json={
            "entity_type": "customer",
            "entity_id": "CUST-1",
            "field_name": "name",
            "existing_value": "Old Name",
            "incoming_value": "New Name",
            "existing_updated_at": (now - timedelta(minutes=5)).isoformat(),
            "incoming_updated_at": now.isoformat(),
            "incoming_timestamp_reliable": True,
        },
    )
    assert lww_ok.json()["decision"] == "apply_incoming"
    assert lww_ok.json()["resulting_value"] == "New Name"

    # 4. Resolve open conflict manually
    open_conflicts = client.get("/api/v1/ownership/conflicts?status=open", headers=headers).json()
    assert len(open_conflicts) == 2

    resolved = client.post(
        f"/api/v1/ownership/conflicts/{conflict_id}/resolve",
        headers=headers,
        json={"resolution_action": "keep_existing"},
    )
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "resolved"
    assert resolved.json()["resolved_value"] == 14
