from __future__ import annotations

import uuid
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory
from app.modules.canonical_model.models import ExternalRecordLink, SalesOrder, SalesOrderLine
from app.modules.ownership.models import OwnershipConflict
from app.modules.sync_engine.service import enqueue_sync_event, process_sync_event
from tests.conftest import ensure_test_field_mapping
from tests.test_module3_auth_manager import _create_conn_and_active_def


def test_1_to_8_sales_order_line_sync_validation_and_tenant_isolation(
    client: TestClient, test_provider_url: str
) -> None:
    headers_a, conn_a = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="SOL-Conn-A"
    )
    org_a = uuid.UUID(headers_a["X-Organization-ID"])

    headers_b, _conn_b = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="SOL-Conn-B"
    )
    prod_b = client.post(
        "/api/v1/canonical/products",
        headers=headers_b,
        json={"sku": "B-SKU-1", "name": "B Prod", "unit_cost": 10},
    ).json()
    order_b = client.post(
        "/api/v1/canonical/sales-orders",
        headers=headers_b,
        json={"order_number": "SO-B-1", "lines": [{"product_id": prod_b["id"], "sku": "B-SKU-1", "quantity": 1, "unit_price": 5}]},
    ).json()

    prod_a = client.post(
        "/api/v1/canonical/products",
        headers=headers_a,
        json={"sku": "A-SKU-1", "name": "A Prod", "unit_cost": 10},
    ).json()

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        # 2. Missing active mapping -> rejected (dead_lettered, sync_mapping_required)
        ev_nomap, _ = enqueue_sync_event(
            db,
            organization_id=org_a,
            connection_id=uuid.UUID(conn_a),
            sync_run_id=None,
            source_mode="manual",
            external_resource="line_items",
            canonical_entity_type="sales_order_line",
            external_record_id="LI-NOMAP",
            dedup_key="sol-nomap",
            payload={"order_number": "SO-A-1", "sku": "A-SKU-1", "quantity": 2, "unit_price": 10},
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_a, sync_event_id=ev_nomap.id).status == "dead_lettered"

        # Configure active mappings for sales_order and sales_order_line
        ensure_test_field_mapping(
            db,
            organization_id=org_a,
            connection_id=uuid.UUID(conn_a),
            external_resource="deals",
            canonical_entity_type="sales_order",
        )
        ensure_test_field_mapping(
            db,
            organization_id=org_a,
            connection_id=uuid.UUID(conn_a),
            external_resource="line_items",
            canonical_entity_type="sales_order_line",
        )
        # Sync parent SalesOrder
        ev_so, _ = enqueue_sync_event(
            db,
            organization_id=org_a,
            connection_id=uuid.UUID(conn_a),
            sync_run_id=None,
            source_mode="manual",
            external_resource="deals",
            canonical_entity_type="sales_order",
            external_record_id="DEAL-100",
            dedup_key="so-deal-100",
            payload={"order_number": "SO-DEAL-100", "status": "confirmed", "total_amount": 50},
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_a, sync_event_id=ev_so.id).status == "processed"

        # 1. Valid mapped order line creates 1 SalesOrderLine
        ev_ok, _ = enqueue_sync_event(
            db,
            organization_id=org_a,
            connection_id=uuid.UUID(conn_a),
            sync_run_id=None,
            source_mode="manual",
            external_resource="line_items",
            canonical_entity_type="sales_order_line",
            external_record_id="LI-1",
            dedup_key="sol-ok-1",
            payload={
                "sales_order_ext_id": "DEAL-100",
                "sku": "A-SKU-1",
                "quantity": 3,
                "unit_price": 12.5,
                "line_number": 1,
                "uom": "PCS",
            },
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_a, sync_event_id=ev_ok.id).status == "processed"
        lines = db.execute(select(SalesOrderLine).where(SalesOrderLine.organization_id == org_a)).scalars().all()
        assert len(lines) == 1
        assert lines[0].product_id == uuid.UUID(prod_a["id"])
        assert lines[0].line_number == 1
        assert lines[0].uom == "PCS"
        assert lines[0].unit_price == Decimal("12.5000")

        # 7. Zero unit_price accepted
        ev_zero, _ = enqueue_sync_event(
            db,
            organization_id=org_a,
            connection_id=uuid.UUID(conn_a),
            sync_run_id=None,
            source_mode="manual",
            external_resource="line_items",
            canonical_entity_type="sales_order_line",
            external_record_id="LI-ZERO",
            dedup_key="sol-zero",
            payload={"sales_order_ext_id": "DEAL-100", "sku": "A-SKU-1", "quantity": 1, "unit_price": 0, "line_number": 2},
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_a, sync_event_id=ev_zero.id).status == "processed"

        # 3, 4, 5, 6, 8: Invalid / cross-tenant payloads rejected (dead_lettered)
        bad_cases = [
            ("LI-MISS-SO", {"sales_order_ext_id": "NO-SUCH-DEAL", "sku": "A-SKU-1", "quantity": 1, "unit_price": 5}),
            ("LI-XT-SO", {"sales_order_id": order_b["id"], "sku": "A-SKU-1", "quantity": 1, "unit_price": 5}),
            ("LI-XT-PROD", {"sales_order_ext_id": "DEAL-100", "product_ext_id": prod_b["id"], "sku": "B-SKU-1", "quantity": 1, "unit_price": 5}),
            ("LI-MISS-PRICE", {"sales_order_ext_id": "DEAL-100", "sku": "A-SKU-1", "quantity": 1}),
            ("LI-NEG-QTY", {"sales_order_ext_id": "DEAL-100", "sku": "A-SKU-1", "quantity": -2, "unit_price": 5}),
        ]
        for idx, (rec_id, bad_payload) in enumerate(bad_cases):
            ev_bad, _ = enqueue_sync_event(
                db,
                organization_id=org_a,
                connection_id=uuid.UUID(conn_a),
                sync_run_id=None,
                source_mode="manual",
                external_resource="line_items",
                canonical_entity_type="sales_order_line",
                external_record_id=rec_id,
                dedup_key=f"sol-bad-{idx}",
                payload=bad_payload,
            )
            db.commit()
            assert process_sync_event(db, organization_id=org_a, sync_event_id=ev_bad.id).status == "dead_lettered"


def test_9_to_16_replay_updates_independent_lines_removal_and_ownership(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_1 = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="SOL-Conn-1"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    manifests = client.get("/api/v1/connectors", headers=headers).json()
    conn_2 = client.post(
        "/api/v1/connections",
        headers=headers,
        json={"connector_manifest_id": manifests[0]["id"], "name": "SOL-Conn-2", "auth_method": "api_key", "base_url": test_provider_url},
    ).json()["id"]

    # Authoritative source for sales_order_line -> conn_1
    assert (
        client.put(
            "/api/v1/ownership/policies",
            headers=headers,
            json={
                "entity_type": "sales_order_line",
                "field_name": "*",
                "strategy": "authoritative_source",
                "authoritative_connection_id": conn_1,
            },
        ).status_code
        == 200
    )

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        for cid in (conn_1, conn_2):
            ensure_test_field_mapping(db, organization_id=org_id, connection_id=uuid.UUID(cid), external_resource="deals", canonical_entity_type="sales_order")
            ensure_test_field_mapping(db, organization_id=org_id, connection_id=uuid.UUID(cid), external_resource="line_items", canonical_entity_type="sales_order_line")

        # Create 2 orders (15: header-only sync compatibility)
        for oext, onum in (("D-1", "SO-M-1"), ("D-2", "SO-M-2")):
            ev, _ = enqueue_sync_event(
                db, organization_id=org_id, connection_id=uuid.UUID(conn_1), sync_run_id=None, source_mode="manual",
                external_resource="deals", canonical_entity_type="sales_order", external_record_id=oext, dedup_key=f"so:{oext}",
                payload={"order_number": onum, "status": "confirmed", "total_amount": 100},
            )
            db.commit()
            assert process_sync_event(db, organization_id=org_id, sync_event_id=ev.id).status == "processed"

        # 11 & 12: Two lines on SO-M-1 + identical SKU on SO-M-2 do not collide
        for rec_id, so_ext, sku, lnum, qty in (
            ("D1-L1", "D-1", "SKU-SHARED", 1, 2),
            ("D1-L2", "D-1", "SKU-OTHER", 2, 4),
            ("D-2:line:1", "D-2", "SKU-SHARED", 1, 5),
        ):
            ev, _ = enqueue_sync_event(
                db, organization_id=org_id, connection_id=uuid.UUID(conn_1), sync_run_id=None, source_mode="manual",
                external_resource="line_items", canonical_entity_type="sales_order_line", external_record_id=rec_id, dedup_key=f"sol:{rec_id}",
                payload={"sales_order_ext_id": so_ext, "sku": sku, "quantity": qty, "unit_price": 10, "line_number": lnum},
            )
            db.commit()
            assert process_sync_event(db, organization_id=org_id, sync_event_id=ev.id).status == "processed"

        # 9 & 13: Replay with deterministic fallback key creates no duplicate
        ev_rep, dedup_flag = enqueue_sync_event(
            db, organization_id=org_id, connection_id=uuid.UUID(conn_1), sync_run_id=None, source_mode="manual",
            external_resource="line_items", canonical_entity_type="sales_order_line", external_record_id="D-2:line:1", dedup_key="sol:D-2:line:1",
            payload={"sales_order_ext_id": "D-2", "sku": "SKU-SHARED", "quantity": 5, "unit_price": 10, "line_number": 1},
        )
        assert dedup_flag is True
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=ev_rep.id).status == "processed"

        # 10 & 14: Updating line 1 on D-1 updates existing row without deleting line 2
        ev_upd, _ = enqueue_sync_event(
            db, organization_id=org_id, connection_id=uuid.UUID(conn_1), sync_run_id=None, source_mode="manual",
            external_resource="line_items", canonical_entity_type="sales_order_line", external_record_id="D1-L1", dedup_key="sol:D1-L1:v2",
            payload={"sales_order_ext_id": "D-1", "sku": "SKU-SHARED", "quantity": 7, "unit_price": 15, "line_number": 1},
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=ev_upd.id).status == "processed"

        so1 = db.execute(select(SalesOrder).where(SalesOrder.organization_id == org_id, SalesOrder.order_number == "SO-M-1")).scalar_one()
        so1_lines = db.execute(select(SalesOrderLine).where(SalesOrderLine.sales_order_id == so1.id).order_by(SalesOrderLine.line_number.asc())).scalars().all()
        assert len(so1_lines) == 2
        assert so1_lines[0].quantity == Decimal("7.0000")
        assert so1_lines[0].unit_price == Decimal("15.0000")
        assert so1_lines[1].quantity == Decimal("4.0000")

        # 16. Non-authoritative conn_2 update queues OwnershipConflict instead of overwriting
        ev_unauth, _ = enqueue_sync_event(
            db, organization_id=org_id, connection_id=uuid.UUID(conn_2), sync_run_id=None, source_mode="manual",
            external_resource="line_items", canonical_entity_type="sales_order_line", external_record_id="C2-D1-L1", dedup_key="sol:c2:1",
            payload={"order_number": "SO-M-1", "sku": "SKU-SHARED", "quantity": 999, "unit_price": 1, "line_number": 1},
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=ev_unauth.id).status == "processed"
        db.refresh(so1_lines[0])
        assert so1_lines[0].quantity == Decimal("7.0000")
        conflicts = db.execute(select(OwnershipConflict).where(OwnershipConflict.organization_id == org_id, OwnershipConflict.entity_type == "sales_order_line")).scalars().all()
        assert len(conflicts) >= 1
