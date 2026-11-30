from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import threading
import time
from unittest.mock import patch
import uuid

from fastapi.testclient import TestClient
import pika
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

from app.core.database import get_session_factory, utcnow
from app.core.messaging import get_redis_client
from app.modules.audit.models import AuditEvent
from app.modules.canonical_model.models import Customer
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.sync_engine.models import OutboxEvent, SyncCheckpoint, SyncEvent, SyncRun
from app.modules.sync_engine.service import (
    dispatch_pending_outbox,
    enqueue_sync_event,
    get_sync_observability_summary,
    recover_stuck_jobs,
    run_scheduled_polling,
    schedule_due_retries,
)
from app.scheduler import (
    acquire_scheduler_lock,
    release_scheduler_lock,
    run_scheduler_tick,
)
from app.worker import process_message
from tests.test_module3_auth_manager import _create_conn_and_active_def


def _setup_pollable_conn(
    client: TestClient,
    test_provider_url: str,
    *,
    conn_name: str = "Pollable Conn",
    healthy: bool = True,
    polling_supported: bool = True,
    next_poll_delta_seconds: int = -60,
) -> tuple[dict[str, str], uuid.UUID, uuid.UUID, uuid.UUID]:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name=conn_name
    )
    conn_id = uuid.UUID(conn_id_str)
    org_id = uuid.UUID(headers["X-Organization-ID"])

    client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"api_key": "test-api-key-valid"},
    )
    m = client.post(
        "/api/v1/mappings",
        headers=headers,
        json={
            "connection_id": str(conn_id),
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

    db = get_session_factory()()
    try:
        conn = db.execute(
            select(IntegrationConnection).where(IntegrationConnection.id == conn_id)
        ).scalar_one()
        conn.status = "active"
        conn.health_status = "healthy" if healthy else "unhealthy"

        if not polling_supported:
            manifest = db.execute(
                select(ConnectorManifest).where(ConnectorManifest.id == conn.connector_manifest_id)
            ).scalar_one()
            manifest.polling_capabilities = {"supported": False}

        cp = SyncCheckpoint(
            organization_id=org_id,
            connection_id=conn_id,
            external_resource="customers",
            canonical_entity_type="customer",
            cursor_value=None,
            poll_interval_seconds=60,
            next_poll_at=utcnow() + timedelta(seconds=next_poll_delta_seconds),
        )
        db.add(cp)
        db.commit()
        cp_id = cp.id
    finally:
        db.close()

    return headers, org_id, conn_id, cp_id


def test_1_due_checkpoint_is_scheduled(client: TestClient, test_provider_url: str) -> None:
    headers, org_id, conn_id, cp_id = _setup_pollable_conn(
        client, test_provider_url, conn_name="Due Poll Conn", next_poll_delta_seconds=-30
    )

    stats = run_scheduler_tick()
    assert stats["checkpoints_polled"] == 1

    db = get_session_factory()()
    try:
        runs = (
            db.execute(
                select(SyncRun).where(
                    SyncRun.organization_id == org_id,
                    SyncRun.connection_id == conn_id,
                    SyncRun.mode == "scheduled_poll",
                )
            )
            .scalars()
            .all()
        )
        assert len(runs) == 1
        assert runs[0].status == "queued"

        events = (
            db.execute(
                select(SyncEvent).where(
                    SyncEvent.organization_id == org_id,
                    SyncEvent.sync_run_id == runs[0].id,
                )
            )
            .scalars()
            .all()
        )
        assert len(events) >= 1
        # Scheduler never processes events inline
        assert all(ev.status == "pending" for ev in events)

        outboxes = (
            db.execute(
                select(OutboxEvent).where(
                    OutboxEvent.organization_id == org_id,
                    OutboxEvent.aggregate_id.in_([ev.id for ev in events]),
                )
            )
            .scalars()
            .all()
        )
        assert len(outboxes) == len(events)
        assert all(ob.status == "published" for ob in outboxes)

        cp = db.execute(select(SyncCheckpoint).where(SyncCheckpoint.id == cp_id)).scalar_one()
        assert cp.last_polled_at is not None
        assert cp.next_poll_at > utcnow()
        assert cp.cursor_value is not None
    finally:
        db.close()

    # Customers are only materialized when the worker processes them, not in scheduler
    assert len(client.get("/api/v1/canonical/customers", headers=headers).json()) == 0


def test_2_future_checkpoint_is_not_scheduled(client: TestClient, test_provider_url: str) -> None:
    _, org_id, conn_id, _ = _setup_pollable_conn(
        client, test_provider_url, conn_name="Future Poll Conn", next_poll_delta_seconds=3600
    )

    stats = run_scheduler_tick()
    assert stats["checkpoints_polled"] == 0

    db = get_session_factory()()
    try:
        runs = (
            db.execute(select(SyncRun).where(SyncRun.organization_id == org_id, SyncRun.connection_id == conn_id))
            .scalars()
            .all()
        )
        assert len(runs) == 0
    finally:
        db.close()


def test_3_disconnected_connection_is_skipped(client: TestClient, test_provider_url: str) -> None:
    _, org_id, conn_id, _ = _setup_pollable_conn(
        client, test_provider_url, conn_name="Disconnected Poll Conn", next_poll_delta_seconds=-30
    )
    db = get_session_factory()()
    try:
        conn = db.execute(
            select(IntegrationConnection).where(IntegrationConnection.id == conn_id)
        ).scalar_one()
        conn.status = "disconnected"
        db.commit()
    finally:
        db.close()

    stats = run_scheduler_tick()
    assert stats["checkpoints_polled"] == 0
    assert stats["checkpoints_skipped"] >= 1

    db = get_session_factory()()
    try:
        runs = (
            db.execute(select(SyncRun).where(SyncRun.organization_id == org_id, SyncRun.connection_id == conn_id))
            .scalars()
            .all()
        )
        assert len(runs) == 0
    finally:
        db.close()


def test_4_unsupported_polling_provider_is_skipped(client: TestClient, test_provider_url: str) -> None:
    _, org_id, conn_id, _ = _setup_pollable_conn(
        client,
        test_provider_url,
        conn_name="No Poll Conn",
        polling_supported=False,
        next_poll_delta_seconds=-30,
    )

    stats = run_scheduler_tick()
    assert stats["checkpoints_polled"] == 0
    assert stats["checkpoints_skipped"] >= 1

    db = get_session_factory()()
    try:
        runs = (
            db.execute(select(SyncRun).where(SyncRun.organization_id == org_id, SyncRun.connection_id == conn_id))
            .scalars()
            .all()
        )
        assert len(runs) == 0
    finally:
        db.close()


def test_5_two_schedulers_cannot_schedule_same_checkpoint_concurrently(
    client: TestClient, test_provider_url: str, test_db_url: str
) -> None:
    _, org_id, conn_id, _ = _setup_pollable_conn(
        client, test_provider_url, conn_name="Concurrent Poll Conn", next_poll_delta_seconds=-30
    )
    engine = create_engine(test_db_url, pool_pre_ping=True)

    def _poll() -> int:
        with Session(engine) as s:
            return run_scheduled_polling(s)["checkpoints_polled"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_poll)
        f2 = pool.submit(_poll)
        total_polled = f1.result() + f2.result()

    assert total_polled == 1
    with Session(engine) as s:
        runs = (
            s.execute(
                select(SyncRun).where(
                    SyncRun.organization_id == org_id,
                    SyncRun.connection_id == conn_id,
                    SyncRun.mode == "scheduled_poll",
                )
            )
            .scalars()
            .all()
        )
        assert len(runs) == 1
    engine.dispose()


def test_6_scheduler_lock_expires_after_crash_and_7_releases_only_own_lock() -> None:
    redis_client = get_redis_client()
    test_key = f"rch:test:scheduler:leader:{uuid.uuid4()}"
    try:
        # Test 7: unique owner token + atomic compare-and-delete
        token_a = acquire_scheduler_lock(redis_client, key=test_key, ttl_seconds=10)
        assert token_a is not None
        assert acquire_scheduler_lock(redis_client, key=test_key, ttl_seconds=10) is None

        # Another instance with wrong token cannot release A's lock
        assert release_scheduler_lock(redis_client, key=test_key, owner_token="wrong-token") is False
        assert redis_client.get(test_key) == token_a

        # Owner A can release its own lock
        assert release_scheduler_lock(redis_client, key=test_key, owner_token=token_a) is True
        assert redis_client.get(test_key) is None

        # Test 6: lock expires after crash (1s TTL, no release)
        crashed_token = acquire_scheduler_lock(redis_client, key=test_key, ttl_seconds=1)
        assert crashed_token is not None
        time.sleep(1.25)
        new_leader = acquire_scheduler_lock(redis_client, key=test_key, ttl_seconds=10)
        assert new_leader is not None
        assert new_leader != crashed_token
        assert release_scheduler_lock(redis_client, key=test_key, owner_token=new_leader) is True
    finally:
        redis_client.delete(test_key)


def test_8_stale_processing_event_is_recovered_and_11_max_retry_respected(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Stale Event Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    conn_id = uuid.UUID(conn_id_str)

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
        ev_retry, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_id,
            sync_run_id=None,
            source_mode="webhook",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="CUST-STALE-1",
            dedup_key="stale-retry-1",
            payload={"ext_id": "CUST-STALE-1", "name": "Recovered Co"},
            max_attempts=3,
        )
        ev_exhausted, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_id,
            sync_run_id=None,
            source_mode="webhook",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="CUST-STALE-2",
            dedup_key="stale-dlq-2",
            payload={"ext_id": "CUST-STALE-2", "name": "Exhausted Co"},
            max_attempts=2,
        )
        # Simulate crashed worker leaving both in 'processing' past timeout
        old_ts = utcnow() - timedelta(seconds=600)
        db.execute(
            update(SyncEvent)
            .where(SyncEvent.id == ev_retry.id)
            .values(status="processing", attempt_count=1, updated_at=old_ts)
        )
        db.execute(
            update(SyncEvent)
            .where(SyncEvent.id == ev_exhausted.id)
            .values(status="processing", attempt_count=2, updated_at=old_ts)
        )
        db.commit()

        rec = recover_stuck_jobs(db, stale_event_timeout_seconds=60)
        assert rec["events_recovered"] == 1
        assert rec["events_dead_lettered"] == 1

        ev1 = db.execute(select(SyncEvent).where(SyncEvent.id == ev_retry.id)).scalar_one()
        ev2 = db.execute(select(SyncEvent).where(SyncEvent.id == ev_exhausted.id)).scalar_one()
        assert ev1.status == "retrying"
        assert ev1.next_retry_at is not None
        assert ev2.status == "dead_lettered"
        assert ev2.next_retry_at is None

        audits = (
            db.execute(
                select(AuditEvent).where(
                    AuditEvent.organization_id == org_id,
                    AuditEvent.operation == "sync.event.recover",
                )
            )
            .scalars()
            .all()
        )
        assert len(audits) == 2

        # Make retry due and verify schedule_due_retries enqueues via OutboxEvent (not inline)
        ev1.next_retry_at = utcnow() - timedelta(seconds=1)
        db.commit()
        enqueued = schedule_due_retries(db, limit=10)
        assert enqueued == 1

        ev1_after = db.execute(select(SyncEvent).where(SyncEvent.id == ev_retry.id)).scalar_one()
        assert ev1_after.status == "pending"
        outboxes = (
            db.execute(
                select(OutboxEvent).where(
                    OutboxEvent.aggregate_id == ev_retry.id,
                    OutboxEvent.status == "pending",
                )
            )
            .scalars()
            .all()
        )
        assert len(outboxes) >= 1
    finally:
        db.close()


def test_9_active_processing_event_is_not_recovered(
    client: TestClient, test_provider_url: str, test_db_url: str
) -> None:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Active Event Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    conn_id = uuid.UUID(conn_id_str)

    from tests.conftest import ensure_test_field_mapping

    engine = create_engine(test_db_url, pool_pre_ping=True)
    with Session(engine) as s:
        ensure_test_field_mapping(
            s,
            organization_id=org_id,
            connection_id=conn_id,
            external_resource="customers",
            canonical_entity_type="customer",
        )
        ev, _ = enqueue_sync_event(
            s,
            organization_id=org_id,
            connection_id=conn_id,
            sync_run_id=None,
            source_mode="webhook",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="CUST-ACTIVE-1",
            dedup_key="active-lock-1",
            payload={"ext_id": "CUST-ACTIVE-1", "name": "Active Co"},
        )
        s.execute(
            update(SyncEvent)
            .where(SyncEvent.id == ev.id)
            .values(status="processing", attempt_count=1, updated_at=utcnow() - timedelta(seconds=600))
        )
        s.commit()
        ev_id = ev.id

    locked_ready = threading.Event()
    release_lock = threading.Event()

    def _hold_active_worker_lock() -> None:
        with Session(engine) as s_worker:
            s_worker.execute(
                select(SyncEvent).where(SyncEvent.id == ev_id).with_for_update()
            ).scalar_one()
            locked_ready.set()
            release_lock.wait(timeout=5)
            s_worker.commit()

    t = threading.Thread(target=_hold_active_worker_lock, daemon=True)
    t.start()
    assert locked_ready.wait(timeout=3)
    try:
        with Session(engine) as s_sched:
            rec = recover_stuck_jobs(s_sched, stale_event_timeout_seconds=60)
            assert rec["events_recovered"] == 0
    finally:
        release_lock.set()
        t.join(timeout=3)

    with Session(engine) as s_check:
        ev_after = s_check.execute(select(SyncEvent).where(SyncEvent.id == ev_id)).scalar_one()
        assert ev_after.status == "processing"
    engine.dispose()


def test_10_stale_running_sync_run_is_recovered(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Stale Run Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    conn_id = uuid.UUID(conn_id_str)

    db = get_session_factory()()
    try:
        run = SyncRun(
            organization_id=org_id,
            connection_id=conn_id,
            mode="scheduled_poll",
            external_resource="customers",
            canonical_entity_type="customer",
            status="running",
            correlation_id="corr-stale-run",
        )
        db.add(run)
        db.flush()
        db.execute(
            update(SyncRun)
            .where(SyncRun.id == run.id)
            .values(updated_at=utcnow() - timedelta(seconds=900))
        )
        db.commit()
        run_id = run.id

        rec = recover_stuck_jobs(db, stale_run_timeout_seconds=120)
        assert rec["runs_recovered"] == 1

        run_after = db.execute(select(SyncRun).where(SyncRun.id == run_id)).scalar_one()
        assert run_after.status == "failed"
        assert run_after.completed_at is not None

        audit = db.execute(
            select(AuditEvent).where(
                AuditEvent.organization_id == org_id,
                AuditEvent.sync_run_id == run_id,
                AuditEvent.operation == "sync.run.recover",
            )
        ).scalar_one_or_none()
        assert audit is not None
    finally:
        db.close()


def test_12_recovered_events_remain_idempotent(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Idem Recovery Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    conn_id = uuid.UUID(conn_id_str)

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
            connection_id=conn_id,
            sync_run_id=None,
            source_mode="scheduled_poll",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="CUST-IDEM-REC-1",
            dedup_key="idem-rec-1",
            payload={"ext_id": "CUST-IDEM-REC-1", "name": "Idempotent Recovered Co"},
            max_attempts=3,
        )
        db.execute(
            update(SyncEvent)
            .where(SyncEvent.id == ev.id)
            .values(status="processing", attempt_count=1, updated_at=utcnow() - timedelta(seconds=600))
        )
        db.commit()
        ev_id = ev.id

        recover_stuck_jobs(db, stale_event_timeout_seconds=60)
        db.execute(
            update(SyncEvent)
            .where(SyncEvent.id == ev_id)
            .values(next_retry_at=utcnow() - timedelta(seconds=1))
        )
        db.commit()
        assert schedule_due_retries(db, limit=10) == 1
    finally:
        db.close()

    msg = json.dumps(
        {
            "type": "sync.event.process",
            "organization_id": str(org_id),
            "sync_event_id": str(ev_id),
        }
    ).encode()
    props = pika.BasicProperties(correlation_id="corr-idem-rec", headers={"organization_id": str(org_id)})
    assert process_message(msg, props) is True
    assert process_message(msg, props) is True

    db = get_session_factory()()
    try:
        customers = (
            db.execute(select(Customer).where(Customer.organization_id == org_id))
            .scalars()
            .all()
        )
        assert len(customers) == 1
        assert customers[0].name == "Idempotent Recovered Co"
    finally:
        db.close()


def test_13_tenant_isolation_is_maintained(client: TestClient, test_provider_url: str) -> None:
    headers_a, org_a, conn_a, _ = _setup_pollable_conn(
        client, test_provider_url, conn_name="Tenant A Poll", next_poll_delta_seconds=-30
    )
    headers_b, org_b, conn_b, _ = _setup_pollable_conn(
        client, test_provider_url, conn_name="Tenant B Poll", next_poll_delta_seconds=-30
    )

    stats = run_scheduler_tick()
    assert stats["checkpoints_polled"] == 2

    db = get_session_factory()()
    try:
        runs_a = db.execute(select(SyncRun).where(SyncRun.organization_id == org_a)).scalars().all()
        runs_b = db.execute(select(SyncRun).where(SyncRun.organization_id == org_b)).scalars().all()
        assert len(runs_a) == 1 and runs_a[0].connection_id == conn_a
        assert len(runs_b) == 1 and runs_b[0].connection_id == conn_b

        obs_a = get_sync_observability_summary(db, organization_id=org_a)
        assert obs_a["last_attempted_sync_at"] is not None
        assert obs_a["next_scheduled_sync_at"] is not None
    finally:
        db.close()


def test_14_rabbitmq_outage_does_not_lose_scheduled_events(
    client: TestClient, test_provider_url: str
) -> None:
    _, org_id, conn_id, _ = _setup_pollable_conn(
        client, test_provider_url, conn_name="RabbitMQ Outage Poll", next_poll_delta_seconds=-30
    )

    with patch(
        "app.modules.sync_engine.service.publish_sync_message",
        side_effect=ConnectionError("RabbitMQ unavailable"),
    ):
        stats = run_scheduler_tick()

    assert stats["checkpoints_polled"] == 1
    assert stats["outbox_dispatched"] == 0

    db = get_session_factory()()
    try:
        events = (
            db.execute(select(SyncEvent).where(SyncEvent.organization_id == org_id))
            .scalars()
            .all()
        )
        assert len(events) >= 1
        outboxes = (
            db.execute(select(OutboxEvent).where(OutboxEvent.organization_id == org_id))
            .scalars()
            .all()
        )
        assert len(outboxes) >= 1
        assert all(ob.status in ("pending", "failed") and ob.publish_attempts >= 1 for ob in outboxes)

        # Once RabbitMQ recovers, dispatch_pending_outbox publishes them
        dispatched = dispatch_pending_outbox(db, limit=100)
        assert dispatched == len(outboxes)
        outboxes_after = (
            db.execute(select(OutboxEvent).where(OutboxEvent.organization_id == org_id))
            .scalars()
            .all()
        )
        assert all(ob.status == "published" for ob in outboxes_after)
    finally:
        db.close()
