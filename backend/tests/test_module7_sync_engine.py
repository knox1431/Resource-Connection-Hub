from __future__ import annotations

import hashlib
import hmac
import json
import uuid

from fastapi.testclient import TestClient

from app.core.database import get_session_factory
from app.modules.sync_engine.service import enqueue_sync_event, process_sync_event
from tests.test_module3_auth_manager import _create_conn_and_active_def


def _sign_webhook(secret: str, payload: dict) -> tuple[bytes, str]:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    return raw, f"sha256={sig}"


def test_webhook_signature_duplicate_delivery_and_loop_prevention(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Webhook Sync Conn"
    )
    secret = "super-strong-webhook-secret-123"
    assert (
        client.post(
            f"/api/v1/connections/{conn_id}/webhook-secret",
            headers=headers,
            json={"webhook_secret": secret},
        ).status_code
        == 200
    )

    # Create active customer mapping
    m = client.post(
        "/api/v1/mappings",
        headers=headers,
        json={
            "connection_id": conn_id,
            "external_resource": "customers",
            "canonical_entity_type": "customer",
            "rules": [
                {"source_field": "ext_id", "target_field": "customer_code"},
                {"source_field": "company_name", "target_field": "name"},
                {"source_field": "contact_email", "target_field": "email"},
            ],
        },
    ).json()
    dry_run = client.post(
        f"/api/v1/mappings/{m['id']}/test", headers=headers,
        json={"sample_payload": {"ext_id": "C-1", "company_name": "Fixture Customer", "contact_email": "buyer@example.com"}},
    )
    assert dry_run.status_code == 200 and dry_run.json()["valid"], dry_run.text
    assert client.post(f"/api/v1/mappings/{m['id']}/activate", headers=headers).status_code == 200

    event_payload = {
        "event_id": "wh-evt-100",
        "resource": "customers",
        "canonical_entity_type": "customer",
        "data": {
            "ext_id": "CUST-WH-1",
            "company_name": "Webhook Corp",
            "contact_email": "ops@webhook-corp.example",
        },
    }
    raw, valid_sig = _sign_webhook(secret, event_payload)

    # 1. Tampered signature MUST be rejected (401)
    bad = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={"Content-Type": "application/json", "X-Test-Provider-Signature": "sha256=deadbeef"},
    )
    assert bad.status_code == 401
    assert bad.json()["error"]["code"] == "invalid_webhook_signature"

    # 2. Valid webhook delivery succeeds and creates canonical customer
    ok = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={"Content-Type": "application/json", "X-Test-Provider-Signature": valid_sig},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["deduplicated"] is False
    assert ok.json()["status"] == "processed"
    assert ok.json()["delivery_guarantee"] == "at_least_once_with_idempotent_deduplication"

    # 3. Duplicate event delivery MUST be deduplicated cleanly (still only 1 customer)
    dup = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={"Content-Type": "application/json", "X-Test-Provider-Signature": valid_sig},
    )
    assert dup.status_code == 200
    assert dup.json()["deduplicated"] is True
    assert len(client.get("/api/v1/canonical/customers", headers=headers).json()) == 1

    # 4. Sync loop prevention: new event_id with identical payload content is skipped as loop_prevented
    echo_payload = dict(event_payload, event_id="wh-evt-101-echo")
    raw_echo, sig_echo = _sign_webhook(secret, echo_payload)
    echo_resp = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw_echo,
        headers={"Content-Type": "application/json", "X-Test-Provider-Signature": sig_echo},
    )
    assert echo_resp.status_code == 200
    assert echo_resp.json()["status"] == "loop_prevented"


def test_manual_sync_checkpoint_and_retry_dead_letter_replay(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Polling Sync Conn"
    )
    client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"api_key": "test-api-key-valid"},
    )
    m = client.post(
        "/api/v1/mappings",
        headers=headers,
        json={
            "connection_id": conn_id,
            "external_resource": "customers",
            "canonical_entity_type": "customer",
            "rules": [
                {"source_field": "ext_id", "target_field": "customer_code"},
                {"source_field": "company_name", "target_field": "name"},
                {"source_field": "contact_email", "target_field": "email"},
            ],
        },
    ).json()
    dry_run = client.post(
        f"/api/v1/mappings/{m['id']}/test", headers=headers,
        json={"sample_payload": {"ext_id": "C-1", "company_name": "Fixture Customer", "contact_email": "buyer@example.com"}},
    )
    assert dry_run.status_code == 200 and dry_run.json()["valid"], dry_run.text
    assert client.post(f"/api/v1/mappings/{m['id']}/activate", headers=headers).status_code == 200

    # 1. Trigger manual sync from Generic Local Test Provider -> persists canonical customers + checkpoint
    run = client.post(
        "/api/v1/sync/runs",
        headers=headers,
        json={
            "connection_id": conn_id,
            "mode": "backfill",
            "resource_operation_name": "list_customers",
            "external_resource": "customers",
            "canonical_entity_type": "customer",
            "process_immediately": True,
        },
    )
    assert run.status_code == 201, run.text
    r_body = run.json()
    assert r_body["status"] == "completed"
    assert r_body["events_processed"] == 2
    assert len(client.get("/api/v1/canonical/customers", headers=headers).json()) == 2
    assert len(client.get("/api/v1/sync/checkpoints", headers=headers).json()) == 1

    # 2. Retry with backoff & Retry-After -> Dead-letter after max_attempts -> Operator Replay succeeds!
    org_id = uuid.UUID(headers["X-Organization-ID"])
    db = get_session_factory()()
    try:
        ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_id),
            sync_run_id=None,
            source_mode="manual",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="CUST-RETRY-1",
            dedup_key="retry-test-key-1",
            payload={
                "ext_id": "CUST-RETRY-1",
                "company_name": "Retry Recovery Co",
                "contact_email": "retry@recovery.example",
            },
            max_attempts=2,
        )
        db.commit()
        ev_id = ev.id

        # Attempt 1: simulated 429 rate_limited with Retry-After=12 -> status='retrying', next_retry_at set
        r1 = process_sync_event(
            db,
            organization_id=org_id,
            sync_event_id=ev_id,
            simulate_retryable_error="rate_limited",
            retry_after_seconds=12,
        )
        assert r1.status == "retrying"
        assert r1.attempt_count == 1
        assert r1.next_retry_at is not None

        # Attempt 2 (max_attempts=2): still fails -> transitions to dead_lettered!
        r2 = process_sync_event(
            db,
            organization_id=org_id,
            sync_event_id=ev_id,
            simulate_retryable_error="timeout",
        )
        assert r2.status == "dead_lettered"
        assert r2.attempt_count == 2
    finally:
        db.close()

    # Verify dead-lettered event appears in DLQ filter
    dlq = client.get("/api/v1/sync/events?status=dead_lettered", headers=headers).json()
    assert any(e["id"] == str(ev_id) for e in dlq)

    # 3. Operator-controlled replay recovers the dead-lettered event to processed!
    replayed = client.post(f"/api/v1/sync/events/{ev_id}/replay", headers=headers)
    assert replayed.status_code == 200, replayed.text
    assert replayed.json()["status"] == "processed"
    assert replayed.json()["replay_count"] == 1
    assert len(client.get("/api/v1/canonical/customers", headers=headers).json()) == 3
