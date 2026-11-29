from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import uuid

from fastapi.testclient import TestClient
import pika
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

from app.core.database import get_session_factory, utcnow
from app.modules.integration_engine.adapters import (
    ErpNextVmsAdapter,
    HubSpotCrmAdapter,
    OdooImsAdapter,
)
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.sync_engine.models import SyncCheckpoint, SyncEvent, SyncRun
from app.modules.sync_engine.service import (
    _resolve_poll_operation_name,
    enqueue_sync_event,
    process_sync_event,
    recover_stuck_jobs,
    run_scheduled_polling,
)
from app.worker import process_message
from tests.test_module3_auth_manager import _create_conn_and_active_def


def _create_async_run_with_events(
    db: Session,
    *,
    org_id: uuid.UUID,
    conn_id: uuid.UUID,
    count: int = 2,
    max_attempts: int = 1,
    prefix: str = "ev",
) -> tuple[SyncRun, list[SyncEvent]]:
    from tests.conftest import ensure_test_field_mapping

    ensure_test_field_mapping(
        db,
        organization_id=org_id,
        connection_id=conn_id,
        external_resource="customers",
        canonical_entity_type="customer",
    )
    run = SyncRun(
        organization_id=org_id,
        connection_id=conn_id,
        mode="scheduled_poll",
        external_resource="customers",
        canonical_entity_type="customer",
        status="queued",
        events_enqueued=count,
        correlation_id=f"corr-{prefix}",
    )
    db.add(run)
    db.flush()

    events: list[SyncEvent] = []
    for idx in range(count):
        ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_id,
            sync_run_id=run.id,
            source_mode="scheduled_poll",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id=f"CUST-{prefix}-{idx}",
            dedup_key=f"p3c2:{prefix}:{idx}",
            payload={"ext_id": f"CUST-{prefix}-{idx}", "name": f"Co {prefix} {idx}"},
            max_attempts=max_attempts,
            correlation_id=f"corr-{prefix}",
        )
        events.append(ev)
    db.commit()
    return run, events


def test_1_async_sync_run_completes_after_both_events_terminal(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P3C2 Complete Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    conn_id = uuid.UUID(conn_id_str)

    db = get_session_factory()()
    try:
        run, events = _create_async_run_with_events(db, org_id=org_id, conn_id=conn_id, count=2, prefix="t1")
        run_id = run.id
        ev_ids = [e.id for e in events]
    finally:
        db.close()

    for ev_id in ev_ids:
        msg = json.dumps(
            {"type": "sync.event.process", "organization_id": str(org_id), "sync_event_id": str(ev_id)}
        ).encode()
        props = pika.BasicProperties(correlation_id="corr-t1", headers={"organization_id": str(org_id)})
        assert process_message(msg, props) is True

    db = get_session_factory()()
    try:
        run_after = db.execute(select(SyncRun).where(SyncRun.id == run_id)).scalar_one()
        assert run_after.status == "completed"
        assert run_after.events_processed == 2
        assert run_after.events_failed == 0
        assert run_after.completed_at is not None
    finally:
        db.close()


def test_2_loop_prevented_counts_as_successful_terminal_outcome(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P3C2 Loop Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    conn_id = uuid.UUID(conn_id_str)

    db = get_session_factory()()
    try:
        from tests.conftest import ensure_test_field_mapping

        ensure_test_field_mapping(
            db,
            organization_id=org_id,
            connection_id=conn_id,
            external_resource="customers",
            canonical_entity_type="customer",
        )
        run = SyncRun(
            organization_id=org_id,
            connection_id=conn_id,
            mode="scheduled_poll",
            external_resource="customers",
            canonical_entity_type="customer",
            status="queued",
            events_enqueued=2,
            correlation_id="corr-loop",
        )
        db.add(run)
        db.flush()
        ev1, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_id,
            sync_run_id=run.id,
            source_mode="scheduled_poll",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="CUST-LP-1",
            dedup_key="p3c2:lp:1",
            payload={"ext_id": "CUST-LP-1", "name": "Loop Co", "_rch_origin": True},
        )
        ev2, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_id,
            sync_run_id=run.id,
            source_mode="scheduled_poll",
            external_resource="customers",
            canonical_entity_type="customer",
            external_record_id="CUST-LP-2",
            dedup_key="p3c2:lp:2",
            payload={"ext_id": "CUST-LP-2", "name": "Real Co"},
        )
        db.commit()

        r1 = process_sync_event(db, organization_id=org_id, sync_event_id=ev1.id)
        assert r1.status == "loop_prevented"
        r2 = process_sync_event(db, organization_id=org_id, sync_event_id=ev2.id)
        assert r2.status == "processed"

        run_after = db.execute(select(SyncRun).where(SyncRun.id == run.id)).scalar_one()
        assert run_after.status == "completed"
        assert run_after.events_processed == 2
        assert run_after.events_failed == 0
        assert run_after.completed_at is not None
    finally:
        db.close()


def test_3_mixed_success_and_failed_produce_partial_failure_and_4_all_failed_produce_failed(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P3C2 Mixed Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    conn_id = uuid.UUID(conn_id_str)

    db = get_session_factory()()
    try:
        # Test 3: partial_failure
        run_mix, evs_mix = _create_async_run_with_events(
            db, org_id=org_id, conn_id=conn_id, count=2, max_attempts=1, prefix="mix"
        )
        process_sync_event(db, organization_id=org_id, sync_event_id=evs_mix[0].id)
        process_sync_event(
            db,
            organization_id=org_id,
            sync_event_id=evs_mix[1].id,
            simulate_retryable_error="timeout",
        )
        mix_after = db.execute(select(SyncRun).where(SyncRun.id == run_mix.id)).scalar_one()
        assert mix_after.status == "partial_failure"
        assert mix_after.events_processed == 1
        assert mix_after.events_dead_lettered == 1
        assert mix_after.completed_at is not None

        # Test 4: all failed -> failed
        run_fail, evs_fail = _create_async_run_with_events(
            db, org_id=org_id, conn_id=conn_id, count=2, max_attempts=1, prefix="fail"
        )
        for ev in evs_fail:
            process_sync_event(
                db,
                organization_id=org_id,
                sync_event_id=ev.id,
                simulate_retryable_error="timeout",
            )
        fail_after = db.execute(select(SyncRun).where(SyncRun.id == run_fail.id)).scalar_one()
        assert fail_after.status == "failed"
        assert fail_after.events_processed == 0
        assert fail_after.events_dead_lettered == 2
        assert fail_after.completed_at is not None
    finally:
        db.close()


def test_5_pending_and_6_retrying_prevent_premature_completion(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P3C2 NonTerminal Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    conn_id = uuid.UUID(conn_id_str)

    db = get_session_factory()()
    try:
        run, evs = _create_async_run_with_events(
            db, org_id=org_id, conn_id=conn_id, count=2, max_attempts=3, prefix="nt"
        )
        # Process first event while second is still pending (Test 5)
        process_sync_event(db, organization_id=org_id, sync_event_id=evs[0].id)
        r_mid1 = db.execute(select(SyncRun).where(SyncRun.id == run.id)).scalar_one()
        assert r_mid1.status == "queued"
        assert r_mid1.completed_at is None
        assert r_mid1.events_processed == 1

        # Second event transitions to retrying (Test 6)
        r_ev2 = process_sync_event(
            db,
            organization_id=org_id,
            sync_event_id=evs[1].id,
            simulate_retryable_error="rate_limited",
        )
        assert r_ev2.status == "retrying"
        r_mid2 = db.execute(select(SyncRun).where(SyncRun.id == run.id)).scalar_one()
        assert r_mid2.status == "queued"
        assert r_mid2.completed_at is None

        # Finally process second event -> completed
        process_sync_event(db, organization_id=org_id, sync_event_id=evs[1].id)
        r_done = db.execute(select(SyncRun).where(SyncRun.id == run.id)).scalar_one()
        assert r_done.status == "completed"
        assert r_done.events_processed == 2
        assert r_done.completed_at is not None
    finally:
        db.close()


def test_7_concurrent_workers_do_not_lose_counters_and_8_no_double_count(
    client: TestClient, test_provider_url: str, test_db_url: str
) -> None:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P3C2 Conc Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    conn_id = uuid.UUID(conn_id_str)

    engine = create_engine(test_db_url, pool_pre_ping=True)
    with Session(engine) as s:
        run, evs = _create_async_run_with_events(
            s, org_id=org_id, conn_id=conn_id, count=4, max_attempts=3, prefix="conc"
        )
        run_id = run.id
        ev_ids = [e.id for e in evs]

    def _work(ev_id: uuid.UUID) -> None:
        with Session(engine) as s:
            process_sync_event(s, organization_id=org_id, sync_event_id=ev_id)

    # Test 7: concurrent workers
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(_work, ev_ids))

    # Test 8: duplicate processing does not double-count
    with Session(engine) as s:
        process_sync_event(s, organization_id=org_id, sync_event_id=ev_ids[0])
        process_sync_event(s, organization_id=org_id, sync_event_id=ev_ids[1])
        run_after = s.execute(select(SyncRun).where(SyncRun.id == run_id)).scalar_one()
        assert run_after.status == "completed"
        assert run_after.events_processed == 4
        assert run_after.events_failed == 0
        assert run_after.completed_at is not None
    engine.dispose()


def test_9_old_queued_runs_finalized_safely_while_active_preserved(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P3C2 Queued Rec Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    conn_id = uuid.UUID(conn_id_str)

    db = get_session_factory()()
    try:
        # Old queued run whose events are all terminal (simulating pre-3C.2 stuck queued run)
        run_done, evs_done = _create_async_run_with_events(
            db, org_id=org_id, conn_id=conn_id, count=2, prefix="qdone"
        )
        # Old queued run that still has a pending event (must be preserved!)
        run_active, evs_active = _create_async_run_with_events(
            db, org_id=org_id, conn_id=conn_id, count=1, prefix="qact"
        )

        old_ts = utcnow() - timedelta(seconds=900)
        db.execute(
            update(SyncEvent)
            .where(SyncEvent.id.in_([e.id for e in evs_done]))
            .values(status="loop_prevented", processed_at=old_ts)
        )
        db.execute(
            update(SyncRun)
            .where(SyncRun.id.in_([run_done.id, run_active.id]))
            .values(status="queued", updated_at=old_ts, completed_at=None)
        )
        db.commit()

        rec = recover_stuck_jobs(db, stale_run_timeout_seconds=120)
        assert rec["runs_recovered"] == 1

        r_done_after = db.execute(select(SyncRun).where(SyncRun.id == run_done.id)).scalar_one()
        r_active_after = db.execute(select(SyncRun).where(SyncRun.id == run_active.id)).scalar_one()
        assert r_done_after.status == "completed"
        assert r_done_after.events_processed == 2
        assert r_done_after.completed_at is not None

        assert r_active_after.status == "queued"
        assert r_active_after.completed_at is None
    finally:
        db.close()


def test_10_completed_run_does_not_block_next_scheduled_poll(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P3C2 Next Poll Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    conn_id = uuid.UUID(conn_id_str)
    client.post(
        f"/api/v1/connections/{conn_id}/credentials",
        headers=headers,
        json={"api_key": "test-api-key-valid"},
    )

    db = get_session_factory()()
    try:
        conn = db.execute(
            select(IntegrationConnection).where(IntegrationConnection.id == conn_id)
        ).scalar_one()
        conn.status = "active"
        conn.health_status = "healthy"
        cp = SyncCheckpoint(
            organization_id=org_id,
            connection_id=conn_id,
            external_resource="customers",
            canonical_entity_type="customer",
            cursor_value=None,
            poll_interval_seconds=60,
            next_poll_at=utcnow() - timedelta(seconds=30),
        )
        db.add(cp)
        db.commit()
        cp_id = cp.id

        # Poll 1: enqueues events and leaves SyncRun queued
        s1 = run_scheduled_polling(db, limit=10)
        assert s1["checkpoints_polled"] == 1

        events = (
            db.execute(
                select(SyncEvent).where(
                    SyncEvent.organization_id == org_id,
                    SyncEvent.connection_id == conn_id,
                )
            )
            .scalars()
            .all()
        )
        assert len(events) >= 1
        for ev in events:
            process_sync_event(db, organization_id=org_id, sync_event_id=ev.id)

        # Make checkpoint due again and verify Poll 2 is NOT blocked
        db.execute(
            update(SyncCheckpoint)
            .where(SyncCheckpoint.id == cp_id)
            .values(next_poll_at=utcnow() - timedelta(seconds=5))
        )
        db.commit()

        s2 = run_scheduled_polling(db, limit=10)
        assert s2["checkpoints_polled"] == 1
    finally:
        db.close()


def test_11_to_17_provider_poll_operation_resolution() -> None:
    odoo_resources = OdooImsAdapter().build_default_definition_payload("http://localhost:8069")[
        "resources"
    ]
    # 11-13: Odoo POST + search_read list operations resolve
    assert _resolve_poll_operation_name(odoo_resources, "products") == "list_products"
    assert _resolve_poll_operation_name(odoo_resources, "inventory") == "list_inventory"
    assert _resolve_poll_operation_name(odoo_resources, "vendors") == "list_vendors"

    # 14: Odoo POST mutations and non-search_read operations are rejected
    mutation_only = [
        {
            "name": "create_products",
            "method": "POST",
            "path": "/jsonrpc",
            "extra": {"odoo_model": "product.product", "odoo_method": "create"},
        },
        {
            "name": "write_products",
            "method": "POST",
            "path": "/jsonrpc",
            "extra": {"odoo_model": "product.product", "odoo_method": "write"},
        },
        {
            "name": "unlink_products",
            "method": "POST",
            "path": "/jsonrpc",
            "extra": {"odoo_model": "product.product", "odoo_method": "unlink"},
        },
        {
            "name": "delete_products",
            "method": "POST",
            "path": "/jsonrpc",
            "extra": {"odoo_model": "product.product", "odoo_method": "unlink"},
        },
        {
            "name": "get_product",
            "method": "POST",
            "path": "/jsonrpc",
            "extra": {"odoo_model": "product.product", "odoo_method": "read"},
        },
        {
            "name": "list_products",
            "method": "POST",
            "path": "/api/products",
            "extra": {"odoo_model": "product.product", "odoo_method": "search_read"},
        },
        {
            "name": "list_products_bad",
            "method": "POST",
            "path": "/jsonrpc",
            "extra": {"odoo_model": "product.product", "odoo_method": "write"},
        },
    ]
    assert _resolve_poll_operation_name(mutation_only, "products") is None

    # 15: HubSpot GET list operations continue working
    hubspot_resources = HubSpotCrmAdapter().build_default_definition_payload("https://api.hubapi.com")[
        "resources"
    ]
    assert _resolve_poll_operation_name(hubspot_resources, "contacts") == "list_contacts"
    assert _resolve_poll_operation_name(hubspot_resources, "companies") == "list_companies"

    # 16: ERPNext GET list operations continue working
    erpnext_resources = ErpNextVmsAdapter().build_default_definition_payload("http://localhost:8080")[
        "resources"
    ]
    assert _resolve_poll_operation_name(erpnext_resources, "vendors") == "list_vendors"
    assert _resolve_poll_operation_name(erpnext_resources, "products") == "list_products"

    # 17: Local Test Provider GET list operations continue working
    local_resources = [
        {"name": "list_customers", "method": "GET", "path": "/api/customers"},
        {"name": "create_customer", "method": "POST", "path": "/api/customers"},
    ]
    assert _resolve_poll_operation_name(local_resources, "customers") == "list_customers"
