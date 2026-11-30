"""Phase 5C Canonical Schema Expansion, Sync Materialization & Migration Tests."""
from __future__ import annotations

import uuid
import pathlib
from decimal import Decimal

import psycopg
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.modules.canonical_model.models import (
    Contact,
    ExternalRecordLink,
    GoodsReceipt,
    GoodsReceiptLine,
    InventoryBalance,
    InventoryLocation,
    Product,
    PurchaseOrderLine,
    PurchaseOrderReference,
)
from app.modules.sync_engine.service import enqueue_sync_event, process_sync_event
from tests.conftest import auth_headers, register_tenant
from tests.test_module3_auth_manager import _create_conn_and_active_def


def test_phase5c_canonical_entities_sync_ownership_and_tenant_isolation(
    client: TestClient, test_provider_url: str
) -> None:
    headers_a, conn_ims = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="Phase5C Primary IMS"
    )
    org_id = uuid.UUID(
        client.get("/api/v1/auth/me", headers=headers_a).json()["active_organization"]["id"]
    )
    manifests = client.get("/api/v1/connectors", headers=headers_a).json()
    conn_secondary = client.post(
        "/api/v1/connections",
        headers=headers_a,
        json={
            "connector_manifest_id": manifests[0]["id"],
            "name": "Phase5C Secondary ERP",
            "auth_method": "api_key",
            "base_url": test_provider_url,
        },
    ).json()["id"]

    # Configure authoritative_source for purchase_order_line & goods_receipt_line -> conn_ims
    for et in ("purchase_order_line", "goods_receipt_line"):
        assert (
            client.put(
                "/api/v1/ownership/policies",
                headers=headers_a,
                json={
                    "entity_type": et,
                    "field_name": "*",
                    "strategy": "authoritative_source",
                    "authoritative_connection_id": conn_ims,
                },
            ).status_code
            == 200
        )

    from tests.conftest import ensure_test_field_mapping

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        for cid in (conn_ims, conn_secondary):
            for res_name, etype in (
                ("products", "product"),
                ("locations", "inventory_location"),
                ("inventory", "inventory_balance"),
                ("contacts", "contact"),
                ("purchase_order_lines", "purchase_order_line"),
                ("purchase_orders", "purchase_order_reference"),
                ("goods_receipts", "goods_receipt"),
                ("goods_receipt_lines", "goods_receipt_line"),
            ):
                ensure_test_field_mapping(
                    db,
                    organization_id=org_id,
                    connection_id=cid,
                    external_resource=res_name,
                    canonical_entity_type=etype,
                )
        # 1. Product with new Phase 5C fields & Decimal precision
        p_ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_ims),
            sync_run_id=None,
            source_mode="manual",
            external_resource="products",
            canonical_entity_type="product",
            external_record_id="PROD-5C-1",
            dedup_key="5c-prod-1",
            payload={
                "sku": "SKU-5C-001",
                "name": "Precision Bearing",
                "description": "608ZZ Stainless",
                "product_type": "storable",
                "uom": "box",
                "unit_cost": "12.3456",
                "sales_price": "24.5000",
                "currency": "USD",
            },
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=p_ev.id).status == "processed"
        prod = db.query(Product).filter(Product.organization_id == org_id, Product.sku == "SKU-5C-001").one()
        assert prod.uom == "box"
        assert prod.product_type == "storable"
        assert prod.description == "608ZZ Stainless"
        assert prod.unit_cost == Decimal("12.3456")
        assert prod.sales_price == Decimal("24.5000")

        # 2. InventoryLocation & InventoryBalance with uom
        loc_ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_ims),
            sync_run_id=None,
            source_mode="manual",
            external_resource="locations",
            canonical_entity_type="inventory_location",
            external_record_id="LOC-5C-1",
            dedup_key="5c-loc-1",
            payload={
                "code": "WH-NORTH/Stock",
                "name": "North Warehouse Stock",
                "location_type": "internal",
                "warehouse_code": "WH-NORTH",
                "company_code": "COMP-1",
            },
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=loc_ev.id).status == "processed"
        loc = db.query(InventoryLocation).filter(InventoryLocation.organization_id == org_id, InventoryLocation.code == "WH-NORTH/Stock").one()
        assert loc.warehouse_code == "WH-NORTH"
        assert loc.company_code == "COMP-1"

        bal_ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_ims),
            sync_run_id=None,
            source_mode="manual",
            external_resource="inventory",
            canonical_entity_type="inventory_balance",
            external_record_id="BAL-5C-1",
            dedup_key="5c-bal-1",
            payload={
                "product_ext_id": "SKU-5C-001",
                "location_code": "WH-NORTH/Stock",
                "on_hand_qty": "25.5000",
                "reserved_qty": "5.2500",
                "available_qty": "20.2500",
                "uom": "box",
            },
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=bal_ev.id).status == "processed"
        bal = db.query(InventoryBalance).filter(InventoryBalance.organization_id == org_id, InventoryBalance.product_id == prod.id).one()
        assert bal.uom == "box"
        assert bal.available_qty == Decimal("20.2500")

        # 3. Contact with unresolved customer_ext_id -> persisted with customer_id=None + unresolved metadata
        c_ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_ims),
            sync_run_id=None,
            source_mode="manual",
            external_resource="contacts",
            canonical_entity_type="contact",
            external_record_id="CONT-5C-1",
            dedup_key="5c-cont-1",
            payload={
                "customer_ext_id": "MISSING-COMP-99",
                "first_name": "Maria",
                "last_name": "Johnson",
                "email": "maria@example.com",
                "phone": "+1-555-0100",
                "job_title": "Procurement Lead",
            },
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=c_ev.id).status == "processed"
        contact = db.query(Contact).filter(Contact.organization_id == org_id).one()
        assert contact.customer_id is None
        assert contact.full_name == "Maria Johnson"
        assert contact.unknown_fields["unresolved_customer_ext_id"] == "MISSING-COMP-99"

        # Update Contact via repeated sync event (different dedup_key, same external_record_id)
        c_upd, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_ims),
            sync_run_id=None,
            source_mode="manual",
            external_resource="contacts",
            canonical_entity_type="contact",
            external_record_id="CONT-5C-1",
            dedup_key="5c-cont-2",
            payload={"job_title": "VP Procurement"},
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=c_upd.id).status == "processed"
        db.refresh(contact)
        assert contact.job_title == "VP Procurement"
        assert db.query(Contact).filter(Contact.organization_id == org_id).count() == 1

        # 4. Unresolved parent PurchaseOrder -> dead_lettered cleanly (no orphan PurchaseOrderLine)
        orphan_pol, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_ims),
            sync_run_id=None,
            source_mode="manual",
            external_resource="purchase_order_lines",
            canonical_entity_type="purchase_order_line",
            external_record_id="POL-ORPHAN",
            dedup_key="5c-pol-orphan",
            payload={"po_number": "PO-DOES-NOT-EXIST", "quantity": 5, "unit_price": 10},
        )
        db.commit()
        orphan_res = process_sync_event(db, organization_id=org_id, sync_event_id=orphan_pol.id)
        assert orphan_res.status == "dead_lettered"
        assert db.query(PurchaseOrderLine).filter(PurchaseOrderLine.organization_id == org_id).count() == 0

        # 5. PurchaseOrderReference + PurchaseOrderLine + GoodsReceipt + GoodsReceiptLine
        po_ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_ims),
            sync_run_id=None,
            source_mode="manual",
            external_resource="purchase_orders",
            canonical_entity_type="purchase_order_reference",
            external_record_id="PO-EXT-5C",
            dedup_key="5c-po-1",
            payload={
                "po_number": "PO-5C-001",
                "status": "submitted",
                "currency": "USD",
                "total_amount": "123.4560",
                "approval_status": "approved",
                "expected_delivery_at": "2026-12-15T10:00:00Z",
                "company_code": "COMP-1",
            },
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=po_ev.id).status == "processed"
        po = db.query(PurchaseOrderReference).filter(PurchaseOrderReference.organization_id == org_id, PurchaseOrderReference.po_number == "PO-5C-001").one()
        assert po.total_amount == Decimal("123.4560")

        pol_ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_ims),
            sync_run_id=None,
            source_mode="manual",
            external_resource="purchase_order_lines",
            canonical_entity_type="purchase_order_line",
            external_record_id="POL-5C-1",
            dedup_key="5c-pol-1",
            payload={
                "purchase_order_ext_id": "PO-EXT-5C",
                "sku": "SKU-5C-001",
                "description": "Bearing line",
                "quantity": "10.0000",
                "uom": "box",
                "unit_price": "12.3456",
            },
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=pol_ev.id).status == "processed"
        pol = db.query(PurchaseOrderLine).filter(PurchaseOrderLine.organization_id == org_id).one()
        assert pol.purchase_order_id == po.id
        assert pol.product_id == prod.id
        assert pol.line_total == Decimal("123.4560")

        # Non-authoritative update to PurchaseOrderReference.total_amount -> OwnershipConflict queued!
        po_bad, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_secondary),
            sync_run_id=None,
            source_mode="manual",
            external_resource="purchase_orders",
            canonical_entity_type="purchase_order_reference",
            external_record_id="PO-EXT-5C-SEC",
            dedup_key="5c-po-sec",
            payload={
                "po_number": "PO-5C-001",
                "status": "cancelled",
                "total_amount": "9999.0000",
            },
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=po_bad.id).status == "processed"
        db.refresh(po)
        assert po.status == "submitted"
        assert po.total_amount == Decimal("123.4560")

        # Also create GoodsReceipt + GoodsReceiptLine
        gr_ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_ims),
            sync_run_id=None,
            source_mode="manual",
            external_resource="goods_receipts",
            canonical_entity_type="goods_receipt",
            external_record_id="GR-EXT-5C",
            dedup_key="5c-gr-1",
            payload={
                "receipt_number": "GR-5C-001",
                "purchase_order_ext_id": "PO-EXT-5C",
                "location_code": "WH-NORTH/Stock",
                "status": "received",
                "received_at": "2026-11-28T11:00:00Z",
                "company_code": "COMP-1",
            },
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=gr_ev.id).status == "processed"
        gr = db.query(GoodsReceipt).filter(GoodsReceipt.organization_id == org_id, GoodsReceipt.receipt_number == "GR-5C-001").one()
        assert gr.purchase_order_reference_id == po.id
        assert gr.location_id == loc.id

        grl_ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=uuid.UUID(conn_ims),
            sync_run_id=None,
            source_mode="manual",
            external_resource="goods_receipt_lines",
            canonical_entity_type="goods_receipt_line",
            external_record_id="GRL-5C-1",
            dedup_key="5c-grl-1",
            payload={
                "goods_receipt_ext_id": "GR-EXT-5C",
                "purchase_order_line_ext_id": "POL-5C-1",
                "sku": "SKU-5C-001",
                "received_quantity": "10.0000",
                "accepted_quantity": "9.5000",
                "rejected_quantity": "0.5000",
                "uom": "box",
            },
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=grl_ev.id).status == "processed"
        grl = db.query(GoodsReceiptLine).filter(GoodsReceiptLine.organization_id == org_id).one()
        assert grl.goods_receipt_id == gr.id
        assert grl.purchase_order_line_id == pol.id
        assert grl.accepted_quantity == Decimal("9.5000")
        assert grl.rejected_quantity == Decimal("0.5000")

        # ExternalRecordLink count check (idempotent)
        assert (
            db.query(ExternalRecordLink)
            .filter(
                ExternalRecordLink.organization_id == org_id,
                ExternalRecordLink.external_record_id == "CONT-5C-1",
            )
            .count()
            == 1
        )

    # Tenant isolation across all new canonical endpoints
    other = register_tenant(client, org_name="Phase5C Isolated Org")
    headers_b = auth_headers(other["access_token"], other["active_organization"]["id"])
    for slug in ("contacts", "purchase-order-references", "purchase-order-lines", "goods-receipts", "goods-receipt-lines"):
        assert len(client.get(f"/api/v1/canonical/{slug}", headers=headers_a).json()) >= 1
        assert client.get(f"/api/v1/canonical/{slug}", headers=headers_b).json() == []


def test_phase5c_alembic_upgrade_and_downgrade_disposable_db(monkeypatch) -> None:
    settings = get_settings()
    base_dsn = settings.database_url.replace("postgresql+psycopg://", "postgresql://")
    admin_dsn = base_dsn.rsplit("/", 1)[0] + "/postgres"
    disp_db = f"rch_mig_test_{uuid.uuid4().hex[:8]}"
    disp_sa_url = settings.database_url.rsplit("/", 1)[0] + f"/{disp_db}"

    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{disp_db}"')

    monkeypatch.setenv("DATABASE_URL", disp_sa_url)
    get_settings.cache_clear()
    try:
        cfg = Config(str(pathlib.Path(__file__).resolve().parents[1] / "alembic.ini"))
        cfg.set_main_option("script_location", str(pathlib.Path(__file__).resolve().parents[1] / "alembic"))
        cfg.set_main_option("sqlalchemy.url", disp_sa_url)
        command.upgrade(cfg, "head")

        engine = create_engine(disp_sa_url)
        insp = inspect(engine)
        tables = set(insp.get_table_names())
        assert {"contacts", "purchase_order_lines", "goods_receipt_lines"}.issubset(tables)
        prod_cols = {c["name"] for c in insp.get_columns("products")}
        assert {"description", "product_type", "uom", "sales_price"}.issubset(prod_cols)
        engine.dispose()

        command.downgrade(cfg, "0010_module9_workflow")
        engine2 = create_engine(disp_sa_url)
        insp2 = inspect(engine2)
        tables2 = set(insp2.get_table_names())
        assert "contacts" not in tables2
        assert "purchase_order_lines" not in tables2
        assert "goods_receipt_lines" not in tables2
        engine2.dispose()
    finally:
        get_settings.cache_clear()
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                (disp_db,),
            )
            conn.execute(f'DROP DATABASE IF EXISTS "{disp_db}"')
