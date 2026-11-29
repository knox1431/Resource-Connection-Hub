from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import uuid
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
import pika
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.canonical_model.models import Customer
from app.modules.sync_engine.models import IdempotencyRecord, OutboxEvent, SyncEvent
from app.modules.sync_engine.service import (
    dispatch_pending_outbox,
    enqueue_sync_event,
    process_sync_event,
)
from app.worker import process_message
from tests.test_module3_auth_manager import _create_conn_and_active_def


def _setup_webhook_conn(client: TestClient, test_provider_url: str, suffix: str) -> tuple[dict, str, str]:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name=f"P3B Conn {suffix}"
    )
    secret = "p3b-webhook-secret"
    resp = client.post(
        f"/api/v1/connections/{conn_id}/webhook-secret",
        headers=headers,
        json={"webhook_secret": secret},
    )
    assert resp.status_code == 200, resp.text
    from app.core.database import get_session_factory
    from tests.conftest import ensure_test_field_mapping

    with get_session_factory()() as db:
        ensure_test_field_mapping(
            db,
            organization_id=headers["X-Organization-ID"],
            connection_id=conn_id,
            external_resource="customers",
            canonical_entity_type="customer",
        )
        db.commit()
    return headers, conn_id, secret


def _sign(secret: str, payload: dict) -> tuple[bytes, str]:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    return raw, f"sha256={sig}"


def test_1_same_webhook_delivered_twice_production_async_path(
    client: TestClient, test_provider_url: str, test_db_url: str, monkeypatch
) -> None:
    monkeypatch.setenv("RCH_SYNC_INLINE_IN_TESTS", "false")
    get_settings.cache_clear()
    try:
        headers, conn_id, secret = _setup_webhook_conn(client, test_provider_url, "wh2")
        raw, sig = _sign(
            secret,
            {
                "event_id": "wh-p3b-001",
                "resource": "customers",
                "canonical_entity_type": "customer",
                "data": {"ext_id": "C-P3B-1", "name": "Async Corp", "email": "async@example.com"},
            },
        )
        r1 = client.post(
            f"/api/v1/webhooks/{conn_id}",
            content=raw,
            headers={"Content-Type": "application/json", "X-Test-Provider-Signature": sig},
        )
        assert r1.status_code == 200
        assert r1.json()["deduplicated"] is False
        # Production path does NOT process inline
        assert r1.json()["status"] == "pending"

        r2 = client.post(
            f"/api/v1/webhooks/{conn_id}",
            content=raw,
            headers={"Content-Type": "application/json", "X-Test-Provider-Signature": sig},
        )
        assert r2.status_code == 200
        assert r2.json()["deduplicated"] is True

        engine = create_engine(test_db_url)
        with Session(engine) as db:
            events = db.execute(select(SyncEvent)).scalars().all()
            outboxes = db.execute(select(OutboxEvent)).scalars().all()
            assert len(events) == 1
            assert len(outboxes) == 1
    finally:
        monkeypatch.setenv("RCH_SYNC_INLINE_IN_TESTS", "true")
        get_settings.cache_clear()


def test_2_same_event_published_twice_idempotent_worker(
    client: TestClient, test_provider_url: str, test_db_url: str, monkeypatch
) -> None:
    monkeypatch.setenv("RCH_SYNC_INLINE_IN_TESTS", "false")
    get_settings.cache_clear()
    try:
        headers, conn_id, secret = _setup_webhook_conn(client, test_provider_url, "pub2")
        raw, sig = _sign(
            secret,
            {
                "event_id": "wh-p3b-002",
                "resource": "customers",
                "canonical_entity_type": "customer",
                "data": {"ext_id": "C-P3B-2", "name": "Dup Pub Corp", "email": "duppub@example.com"},
            },
        )
        r = client.post(
            f"/api/v1/webhooks/{conn_id}",
            content=raw,
            headers={"Content-Type": "application/json", "X-Test-Provider-Signature": sig},
        )
        ev_id = r.json()["event_id"]
        org_id = headers["X-Organization-ID"]
        props = pika.BasicProperties(correlation_id="c1", headers={"organization_id": org_id})
        body = json.dumps({"type": "sync.event.process", "organization_id": org_id, "sync_event_id": ev_id}).encode()

        assert process_message(body, props) is True
        assert process_message(body, props) is True

        engine = create_engine(test_db_url)
        with Session(engine) as db:
            customers = db.execute(select(Customer)).scalars().all()
            idems = db.execute(select(IdempotencyRecord)).scalars().all()
            assert len(customers) == 1
            assert len(idems) == 1
    finally:
        monkeypatch.setenv("RCH_SYNC_INLINE_IN_TESTS", "true")
        get_settings.cache_clear()


def test_3_two_workers_attempting_same_event_concurrently(
    client: TestClient, test_provider_url: str, test_db_url: str, monkeypatch
) -> None:
    monkeypatch.setenv("RCH_SYNC_INLINE_IN_TESTS", "false")
    get_settings.cache_clear()
    try:
        headers, conn_id, secret = _setup_webhook_conn(client, test_provider_url, "w2")
        raw, sig = _sign(
            secret,
            {
                "event_id": "wh-p3b-003",
                "resource": "customers",
                "canonical_entity_type": "customer",
                "data": {"ext_id": "C-P3B-3", "name": "Race Worker Corp", "email": "race@example.com"},
            },
        )
        ev_id = client.post(
            f"/api/v1/webhooks/{conn_id}",
            content=raw,
            headers={"Content-Type": "application/json", "X-Test-Provider-Signature": sig},
        ).json()["event_id"]
        org_id = headers["X-Organization-ID"]
        props = pika.BasicProperties(correlation_id="c2", headers={"organization_id": org_id})
        body = json.dumps({"type": "sync.event.process", "organization_id": org_id, "sync_event_id": ev_id}).encode()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(process_message, body, props)
            f2 = pool.submit(process_message, body, props)
            assert f1.result() is True
            assert f2.result() is True

        engine = create_engine(test_db_url)
        with Session(engine) as db:
            assert len(db.execute(select(Customer)).scalars().all()) == 1
            ev = db.get(SyncEvent, uuid.UUID(ev_id))
            assert ev is not None and ev.status == "processed"
            assert ev.attempt_count == 1
    finally:
        monkeypatch.setenv("RCH_SYNC_INLINE_IN_TESTS", "true")
        get_settings.cache_clear()


def test_4_two_outbox_dispatchers_running_concurrently(
    client: TestClient, test_provider_url: str, test_db_url: str
) -> None:
    headers, conn_id, _ = _setup_webhook_conn(client, test_provider_url, "ob2")
    org_id = uuid.UUID(headers["X-Organization-ID"])
    engine = create_engine(test_db_url)
    with Session(engine) as db:
        enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_id),
            sync_run_id=None,
            source_mode="manual",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="C-OB-1",
            dedup_key="ob-race-1",
            payload={"ext_id": "C-OB-1", "name": "Outbox Race"},
        )
        db.commit()

    def _dispatch_one() -> int:
        with Session(engine) as s:
            return dispatch_pending_outbox(s, limit=10)

    with patch("app.modules.sync_engine.service.publish_sync_message") as mock_pub:
        with ThreadPoolExecutor(max_workers=2) as pool:
            r1 = pool.submit(_dispatch_one)
            r2 = pool.submit(_dispatch_one)
            total = r1.result() + r2.result()
        assert total == 1
        assert mock_pub.call_count == 1


def test_5_rabbitmq_publish_failure_keeps_outbox_recoverable(
    client: TestClient, test_provider_url: str, test_db_url: str
) -> None:
    headers, conn_id, _ = _setup_webhook_conn(client, test_provider_url, "rmqfail")
    org_id = uuid.UUID(headers["X-Organization-ID"])
    engine = create_engine(test_db_url)
    with Session(engine) as db:
        ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_id),
            sync_run_id=None,
            source_mode="manual",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="C-FAIL-1",
            dedup_key="rmq-fail-1",
            payload={"ext_id": "C-FAIL-1", "name": "Fail First"},
        )
        db.commit()
        ev_id = ev.id

    with patch(
        "app.modules.sync_engine.service.publish_sync_message",
        side_effect=RuntimeError("broker confirm failed"),
    ):
        with Session(engine) as db:
            assert dispatch_pending_outbox(db, limit=10) == 0
            ob = db.execute(select(OutboxEvent).where(OutboxEvent.aggregate_id == ev_id)).scalar_one()
            assert ob.status == "pending"
            assert ob.publish_attempts == 1
            assert "broker confirm failed" in (ob.last_error or "")

    # Recovers on next dispatch
    with patch("app.modules.sync_engine.service.publish_sync_message") as mock_ok:
        with Session(engine) as db:
            assert dispatch_pending_outbox(db, limit=10) == 1
            assert mock_ok.call_count == 1
            ob = db.execute(select(OutboxEvent).where(OutboxEvent.aggregate_id == ev_id)).scalar_one()
            assert ob.status == "published"


def test_6_worker_crash_before_ack_and_7_invalid_org_id(
    client: TestClient, test_provider_url: str, test_db_url: str
) -> None:
    # 7. Invalid / missing / mismatched org IDs are rejected safely (False -> DLQ)
    bad_props = pika.BasicProperties(correlation_id="bad", headers={})
    assert process_message(b"{}", bad_props) is False
    bad_uuid_props = pika.BasicProperties(correlation_id="bad2", headers={"organization_id": "not-a-uuid"})
    assert (
        process_message(
            json.dumps({"type": "sync.event.process", "organization_id": "not-a-uuid", "sync_event_id": str(uuid.uuid4())}).encode(),
            bad_uuid_props,
        )
        is False
    )

    # 6. Simulated crash before ack leaves SyncEvent unprocessed and recoverable
    headers, conn_id, _ = _setup_webhook_conn(client, test_provider_url, "crash")
    org_id = uuid.UUID(headers["X-Organization-ID"])
    engine = create_engine(test_db_url)
    with Session(engine) as db:
        ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_id),
            sync_run_id=None,
            source_mode="manual",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="C-CRASH-1",
            dedup_key="crash-1",
            payload={"ext_id": "C-CRASH-1", "name": "Crash Recovery"},
        )
        db.commit()
        ev_id = ev.id

    props = pika.BasicProperties(correlation_id="c6", headers={"organization_id": str(org_id)})
    body = json.dumps({"type": "sync.event.process", "organization_id": str(org_id), "sync_event_id": str(ev_id)}).encode()

    with patch("app.worker.process_sync_event", side_effect=RuntimeError("simulated crash")):
        try:
            process_message(body, props)
        except RuntimeError:
            pass

    # Recovery succeeds on redelivery
    assert process_message(body, props) is True
    with Session(engine) as db:
        ev_after = db.get(SyncEvent, ev_id)
        assert ev_after is not None and ev_after.status == "processed"


def test_8_duplicate_canonical_entity_prevention_and_9_retry_and_10_processed_replay(
    client: TestClient, test_provider_url: str, test_db_url: str
) -> None:
    headers, conn_id, secret = _setup_webhook_conn(client, test_provider_url, "dupcan")
    # 8. Two different webhook event_ids with same customer_code -> 1 canonical customer
    raw1, sig1 = _sign(
        secret,
        {
            "event_id": "wh-c8-1",
            "resource": "customers",
            "canonical_entity_type": "customer",
            "data": {"customer_code": "SAME-CODE-8", "name": "Same Entity", "email": "same8@example.com"},
        },
    )
    raw2, sig2 = _sign(
        secret,
        {
            "event_id": "wh-c8-2",
            "resource": "customers",
            "canonical_entity_type": "customer",
            "data": {"customer_code": "SAME-CODE-8", "name": "Same Entity Updated", "email": "same8@example.com"},
        },
    )
    r1 = client.post(f"/api/v1/webhooks/{conn_id}", content=raw1, headers={"Content-Type": "application/json", "X-Test-Provider-Signature": sig1})
    r2 = client.post(f"/api/v1/webhooks/{conn_id}", content=raw2, headers={"Content-Type": "application/json", "X-Test-Provider-Signature": sig2})
    assert r1.status_code == 200 and r2.status_code == 200
    assert len(client.get("/api/v1/canonical/customers", headers=headers).json()) == 1

    # 10. Replaying an already-processed event is an idempotent no-op
    ev1_id = r1.json()["event_id"]
    rep_ok = client.post(f"/api/v1/sync/events/{ev1_id}/replay", headers=headers)
    assert rep_ok.status_code == 200
    assert rep_ok.json()["status"] == "processed"
    assert rep_ok.json()["replay_count"] == 0

    # 9. Dead-lettered event replay succeeds
    engine = create_engine(test_db_url)
    with Session(engine) as db:
        ev_dlq, _ = enqueue_sync_event(
            db,
            organization_id=uuid.UUID(headers["X-Organization-ID"]),
            connection_id=uuid.UUID(conn_id),
            sync_run_id=None,
            source_mode="manual",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="C-DLQ-9",
            dedup_key="dlq-9",
            payload={"customer_code": "DLQ-9", "name": "Recovered Customer"},
            max_attempts=1,
        )
        db.commit()
        ev_dlq_id = ev_dlq.id
        res = process_sync_event(
            db,
            organization_id=uuid.UUID(headers["X-Organization-ID"]),
            sync_event_id=ev_dlq_id,
            simulate_retryable_error="timeout",
        )
        assert res.status == "dead_lettered"

    rep_dlq = client.post(f"/api/v1/sync/events/{ev_dlq_id}/replay", headers=headers)
    assert rep_dlq.status_code == 200
    assert rep_dlq.json()["status"] == "processed"
    assert rep_dlq.json()["replay_count"] == 1
