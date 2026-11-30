"""Idempotent Demo Seed Script for Resource Coordination Hub (RCH).

Creates:
- Platform Super Admin (superadmin@oswarteck.com)
- 3 Demo Tenants:
  1. Apex Manufacturing (apex-mfg, active) — full order-to-procurement, inventory, history, governance
  2. Northstar Retail (northstar-retail, active) — secondary tenant for isolation & BYOB Telegram
  3. Legacy Corp (legacy-corp, suspended) — suspended tenant for Super Admin demo

Safe to run repeatedly: never duplicates records and never overwrites real external credentials.
Usage:
  cd backend && .venv/bin/python -m scripts.seed_demo
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_session_factory, utcnow
from app.core.security import hash_password
from app.modules.canonical_model.models import (
    Customer,
    ExternalRecordLink,
    GoodsReceipt,
    GoodsReceiptLine,
    InventoryBalance,
    InventoryLocation,
    Product,
    PurchaseOrderLine,
    PurchaseOrderReference,
    PurchaseRequest,
    PurchaseRequestLine,
    SalesOrder,
    SalesOrderLine,
    StockMovement,
    Vendor,
)
from app.modules.capability_discovery.models import DiscoveredCapability
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.governance.history_service import record_historical_event, record_inventory_snapshot
from app.modules.governance.models import DataGovernancePolicy
from app.modules.identity.models import Membership, Organization, User
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.mapping_engine.models import FieldMapping
from app.modules.ownership.models import OwnershipPolicy
from scripts.provision_platform_admin import provision_platform_admin

DEMO_PASSWORD = os.environ.get("RCH_DEMO_PASSWORD", "OswarDemo#2026")


def _ensure_org(db: Session, *, name: str, slug: str, is_active: bool) -> Organization:
    org = db.execute(select(Organization).where(Organization.slug == slug)).scalar_one_or_none()
    if org is None:
        org = Organization(name=name, slug=slug, is_active=is_active)
        db.add(org)
        db.flush()
    return org


def _ensure_user_and_membership(
    db: Session,
    *,
    org: Organization,
    email: str,
    full_name: str,
    role: str,
) -> User:
    clean_email = email.lower().strip()
    user = db.execute(select(User).where(User.email == clean_email)).scalar_one_or_none()
    if user is None:
        user = User(
            email=clean_email,
            full_name=full_name,
            password_hash=hash_password(DEMO_PASSWORD),
            is_active=True,
            is_platform_admin=False,
        )
        db.add(user)
        db.flush()
    else:
        user.password_hash = hash_password(DEMO_PASSWORD)
        user.is_active = True
    mem = db.execute(
        select(Membership).where(
            Membership.organization_id == org.id,
            Membership.user_id == user.id,
        )
    ).scalar_one_or_none()
    if mem is None:
        db.add(Membership(organization_id=org.id, user_id=user.id, role=role, is_active=True))
        db.flush()
    return user


def _ensure_test_provider_manifest(db: Session, org: Organization) -> ConnectorManifest:
    m = db.execute(
        select(ConnectorManifest).where(
            ConnectorManifest.organization_id == org.id,
            ConnectorManifest.connector_key == "generic-local-test-provider",
        )
    ).scalar_one_or_none()
    if m is None:
        m = ConnectorManifest(
            organization_id=org.id,
            connector_key="generic-local-test-provider",
            provider_name="RCH Local Test Harness (Synthetic)",
            product_name="Generic Local Test Provider",
            product_version="1.0",
            connector_version="1.0.0",
            auth_methods=["api_key", "bearer_token"],
            supported_resources=[
                {"name": "customers", "endpoint_path": "/api/customers", "operations": ["read", "list", "create"], "supports_write": True},
                {"name": "products", "endpoint_path": "/api/products", "operations": ["read", "list"]},
                {"name": "inventory", "endpoint_path": "/api/inventory", "operations": ["read", "list"]},
                {"name": "orders", "endpoint_path": "/api/orders", "operations": ["read", "list", "create"], "supports_write": True},
                {"name": "reservations", "endpoint_path": "/api/reservations", "operations": ["read", "list", "create", "delete", "compensate"], "supports_write": True, "supports_delete": True, "supports_compensation": True},
                {"name": "purchase_orders", "endpoint_path": "/api/purchase-orders", "operations": ["read", "list", "create"], "supports_write": True},
                {"name": "goods_receipts", "endpoint_path": "/api/goods-receipts", "operations": ["read", "list", "create"], "supports_write": True},
            ],
            supported_operations=["read", "list", "create", "delete", "compensate"],
            read_write_capabilities={
                "customers": {"read": True, "write": True},
                "products": {"read": True, "write": False},
                "inventory": {"read": True, "write": False},
                "orders": {"read": True, "write": True},
                "reservations": {"read": True, "write": True, "delete": True, "compensate": True},
                "purchase_orders": {"read": True, "write": True},
                "goods_receipts": {"read": True, "write": True},
            },
            pagination_capabilities={"strategies": ["cursor", "offset"]},
            webhook_capabilities={"supported": True},
            polling_capabilities={"supported": True},
            rate_limit_behavior={"requests_per_minute": 120},
            is_test_provider=True,
            manifest_checksum="demo-seed-checksum-v1",
            status="active",
        )
        db.add(m)
        db.flush()
    return m


def _ensure_connection(
    db: Session,
    *,
    org: Organization,
    manifest: ConnectorManifest,
    name: str,
) -> IntegrationConnection:
    conn = db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.organization_id == org.id,
            IntegrationConnection.name == name,
        )
    ).scalar_one_or_none()
    if conn is None:
        conn = IntegrationConnection(
            organization_id=org.id,
            connector_manifest_id=manifest.id,
            name=name,
            base_url="http://test-provider:8100",
            auth_method="api_key",
            is_test_provider=True,
            status="active",
            health_status="healthy",
            last_health_check_at=utcnow(),
        )
        db.add(conn)
        db.flush()
    return conn


def seed_demo_data() -> dict[str, str]:
    provision_platform_admin(
        email=os.environ.get("RCH_PLATFORM_ADMIN_EMAIL", "superadmin@oswarteck.com"),
        password=os.environ.get("RCH_PLATFORM_ADMIN_PASSWORD", DEMO_PASSWORD),
        full_name="OSWAR Platform Admin",
    )

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        # 1. Tenants
        apex = _ensure_org(db, name="Apex Manufacturing", slug="apex-mfg", is_active=True)
        northstar = _ensure_org(db, name="Northstar Retail", slug="northstar-retail", is_active=True)
        legacy = _ensure_org(db, name="Legacy Corp", slug="legacy-corp", is_active=False)

        # Users
        _ensure_user_and_membership(db, org=apex, email="owner@apex-mfg.demo", full_name="Apex Owner", role="owner")
        _ensure_user_and_membership(db, org=apex, email="operator@apex-mfg.demo", full_name="Apex Operator", role="operator")
        _ensure_user_and_membership(db, org=apex, email="approver@apex-mfg.demo", full_name="Apex Approver", role="approver")
        _ensure_user_and_membership(db, org=apex, email="viewer@apex-mfg.demo", full_name="Apex Viewer", role="viewer")
        _ensure_user_and_membership(db, org=northstar, email="owner@northstar.demo", full_name="Northstar Owner", role="owner")
        _ensure_user_and_membership(db, org=legacy, email="owner@legacy.demo", full_name="Legacy Owner", role="owner")

        # 2. Apex Connections, Capabilities, Mappings
        apex_manifest = _ensure_test_provider_manifest(db, apex)
        apex_conn = _ensure_connection(db, org=apex, manifest=apex_manifest, name="Apex Test ERP (Synthetic)")

        for res_name, path in (
            ("customers", "/api/customers"),
            ("products", "/api/products"),
            ("inventory", "/api/inventory"),
            ("orders", "/api/orders"),
            ("purchase_orders", "/api/purchase-orders"),
            ("goods_receipts", "/api/goods-receipts"),
        ):
            cap = db.execute(
                select(DiscoveredCapability).where(
                    DiscoveredCapability.connection_id == apex_conn.id,
                    DiscoveredCapability.resource_name == res_name,
                )
            ).scalar_one_or_none()
            if cap is None:
                db.add(
                    DiscoveredCapability(
                        organization_id=apex.id,
                        connection_id=apex_conn.id,
                        resource_name=res_name,
                        discovery_source="api_metadata",
                        metadata_available=True,
                        endpoint_path=path,
                        fields=[{"name": "ext_id", "type": "string", "required": True}],
                        relationships=[],
                        supported_operations=["read", "list"],
                        unsupported_operations=[],
                        supports_read=True,
                        supports_write=False,
                        supports_delete=False,
                        discovered_at=utcnow(),
                    )
                )

        existing_map = db.execute(
            select(FieldMapping).where(
                FieldMapping.organization_id == apex.id,
                FieldMapping.connection_id == apex_conn.id,
                FieldMapping.external_resource == "customers",
            )
        ).scalar_one_or_none()
        if existing_map is None:
            db.add(
                FieldMapping(
                    organization_id=apex.id,
                    connection_id=apex_conn.id,
                    external_resource="customers",
                    canonical_entity_type="customer",
                    version=1,
                    status="active",
                    origin="manual",
                    rules=[
                        {"source_field": "code", "target_field": "customer_code", "transform": "none", "required": True},
                        {"source_field": "name", "target_field": "name", "transform": "none", "required": True},
                    ],
                )
            )

        # 3. Apex Master Data & Shortage Scenario
        cust = db.execute(
            select(Customer).where(Customer.organization_id == apex.id, Customer.customer_code == "CUST-APEX-01")
        ).scalar_one_or_none()
        if cust is None:
            cust = Customer(
                organization_id=apex.id,
                customer_code="CUST-APEX-01",
                name="Apex Industrial Buyer",
                email="buyer@industrial.demo",
                currency="USD",
                status="active",
                provenance={"source": "seed_demo", "synthetic": True},
            )
            db.add(cust)
            db.flush()

        ext_link = db.execute(
            select(ExternalRecordLink).where(
                ExternalRecordLink.organization_id == apex.id,
                ExternalRecordLink.connection_id == apex_conn.id,
                ExternalRecordLink.external_resource == "customers",
                ExternalRecordLink.external_record_id == "EXT-APEX-CUST-1",
            )
        ).scalar_one_or_none()
        if ext_link is None:
            db.add(
                ExternalRecordLink(
                    organization_id=apex.id,
                    connection_id=apex_conn.id,
                    canonical_entity_type="customer",
                    canonical_entity_id=cust.id,
                    external_resource="customers",
                    external_record_id="EXT-APEX-CUST-1",
                    last_synced_hash="seed-hash-cust-1",
                )
            )

        vendor = db.execute(
            select(Vendor).where(Vendor.organization_id == apex.id, Vendor.vendor_code == "VEND-APEX-01")
        ).scalar_one_or_none()
        if vendor is None:
            vendor = Vendor(
                organization_id=apex.id,
                vendor_code="VEND-APEX-01",
                name="Precision Valve Supply Co.",
                contact_email="orders@precisionvalve.demo",
                status="active",
                provenance={"source": "seed_demo", "synthetic": True},
            )
            db.add(vendor)
            db.flush()

        loc = db.execute(
            select(InventoryLocation).where(
                InventoryLocation.organization_id == apex.id, InventoryLocation.code == "WH-APEX-MAIN"
            )
        ).scalar_one_or_none()
        if loc is None:
            loc = InventoryLocation(
                organization_id=apex.id,
                code="WH-APEX-MAIN",
                name="Apex Main Warehouse",
                location_type="warehouse",
                provenance={"source": "seed_demo", "synthetic": True},
            )
            db.add(loc)
            db.flush()

        valve = db.execute(
            select(Product).where(Product.organization_id == apex.id, Product.sku == "VALVE-42")
        ).scalar_one_or_none()
        if valve is None:
            valve = Product(
                organization_id=apex.id,
                sku="VALVE-42",
                name="High-Pressure Control Valve",
                uom="ea",
                unit_cost=Decimal("125.50"),
                currency="USD",
                status="active",
                provenance={"source": "seed_demo", "synthetic": True},
            )
            db.add(valve)
            db.flush()

        sensor = db.execute(
            select(Product).where(Product.organization_id == apex.id, Product.sku == "SENSOR-09")
        ).scalar_one_or_none()
        if sensor is None:
            sensor = Product(
                organization_id=apex.id,
                sku="SENSOR-09",
                name="Industrial Flow Sensor",
                uom="ea",
                unit_cost=Decimal("45.00"),
                currency="USD",
                status="active",
                provenance={"source": "seed_demo", "synthetic": True},
            )
            db.add(sensor)
            db.flush()

        for prod_obj, qty in ((valve, Decimal("3")), (sensor, Decimal("50"))):
            bal = db.execute(
                select(InventoryBalance).where(
                    InventoryBalance.organization_id == apex.id,
                    InventoryBalance.product_id == prod_obj.id,
                    InventoryBalance.location_id == loc.id,
                )
            ).scalar_one_or_none()
            if bal is None:
                bal = InventoryBalance(
                    organization_id=apex.id,
                    product_id=prod_obj.id,
                    location_id=loc.id,
                    on_hand_qty=qty,
                    reserved_qty=Decimal("0"),
                    available_qty=qty,
                    uom="ea",
                    provenance={"source": "seed_demo", "synthetic": True},
                )
                db.add(bal)
                db.flush()

        # Sales order ready for shortage demo (requests 10 VALVE-42 when only 3 available)
        so = db.execute(
            select(SalesOrder).where(SalesOrder.organization_id == apex.id, SalesOrder.order_number == "SO-APEX-DEMO-1")
        ).scalar_one_or_none()
        if so is None:
            so = SalesOrder(
                organization_id=apex.id,
                customer_id=cust.id,
                order_number="SO-APEX-DEMO-1",
                status="pending",
                total_amount=Decimal("1480.00"),
                currency="USD",
                provenance={"source": "seed_demo", "synthetic": True},
            )
            db.add(so)
            db.flush()
            db.add(
                SalesOrderLine(
                    organization_id=apex.id,
                    sales_order_id=so.id,
                    line_number=1,
                    product_id=valve.id,
                    sku="VALVE-42",
                    quantity=Decimal("10"),
                    unit_price=Decimal("125.50"),
                )
            )
            db.add(
                SalesOrderLine(
                    organization_id=apex.id,
                    sales_order_id=so.id,
                    line_number=2,
                    product_id=sensor.id,
                    sku="SENSOR-09",
                    quantity=Decimal("5"),
                    unit_price=Decimal("45.00"),
                )
            )

        # Historical procurement & goods receipt example
        po = db.execute(
            select(PurchaseOrderReference).where(
                PurchaseOrderReference.organization_id == apex.id,
                PurchaseOrderReference.po_number == "PO-APEX-HIST-1",
            )
        ).scalar_one_or_none()
        if po is None:
            pr = PurchaseRequest(
                organization_id=apex.id,
                request_number="PR-APEX-HIST-1",
                vendor_id=vendor.id,
                status="ordered",
                total_estimated_amount=Decimal("1255.00"),
                currency="USD",
            )
            db.add(pr)
            db.flush()
            db.add(
                PurchaseRequestLine(
                    organization_id=apex.id,
                    purchase_request_id=pr.id,
                    product_id=valve.id,
                    sku="VALVE-42",
                    quantity=Decimal("10"),
                    estimated_unit_cost=Decimal("125.50"),
                )
            )
            po = PurchaseOrderReference(
                organization_id=apex.id,
                purchase_request_id=pr.id,
                vendor_id=vendor.id,
                po_number="PO-APEX-HIST-1",
                status="received",
                approval_status="approved",
                total_amount=Decimal("1255.00"),
                currency="USD",
            )
            db.add(po)
            db.flush()
            po_line = PurchaseOrderLine(
                organization_id=apex.id,
                purchase_order_id=po.id,
                product_id=valve.id,
                sku="VALVE-42",
                quantity=Decimal("10"),
                unit_price=Decimal("125.50"),
                line_total=Decimal("1255.00"),
            )
            db.add(po_line)
            db.flush()
            gr = GoodsReceipt(
                organization_id=apex.id,
                purchase_order_reference_id=po.id,
                location_id=loc.id,
                receipt_number="GR-APEX-HIST-1",
                status="accepted",
                received_at=utcnow() - timedelta(days=1),
            )
            db.add(gr)
            db.flush()
            db.add(
                GoodsReceiptLine(
                    organization_id=apex.id,
                    goods_receipt_id=gr.id,
                    purchase_order_line_id=po_line.id,
                    product_id=valve.id,
                    sku="VALVE-42",
                    received_quantity=Decimal("10"),
                    accepted_quantity=Decimal("10"),
                    rejected_quantity=Decimal("0"),
                    damaged_quantity=Decimal("0"),
                    accounting_status="posted",
                    accounted_at=utcnow() - timedelta(days=1),
                )
            )

        # Historical events & inventory snapshots (idempotent)
        now = utcnow()
        record_historical_event(
            db,
            organization_id=apex.id,
            domain="sales",
            event_type="sales_order.created",
            canonical_entity_type="sales_order",
            canonical_entity_id=so.id,
            product_id=valve.id,
            location_id=loc.id,
            sku="VALVE-42",
            source_connection_id=apex_conn.id,
            provider_key="generic-local-test-provider",
            external_record_id="EXT-SO-APEX-1",
            collection_method="seed_demo",
            idempotency_key="demo:apex:sales:1",
            observation_at=now - timedelta(hours=2),
            quantity=Decimal("10"),
            unit="ea",
            unit_price=Decimal("125.50"),
            currency="USD",
        )
        record_historical_event(
            db,
            organization_id=apex.id,
            domain="product",
            event_type="product.catalog_recorded",
            canonical_entity_type="product",
            canonical_entity_id=valve.id,
            product_id=valve.id,
            sku="VALVE-42",
            source_connection_id=apex_conn.id,
            provider_key="generic-local-test-provider",
            collection_method="seed_demo",
            idempotency_key="demo:apex:product:valve42",
            observation_at=now - timedelta(days=7),
            unit="ea",
            unit_price=Decimal("125.50"),
            currency="USD",
        )
        record_historical_event(
            db,
            organization_id=apex.id,
            domain="procurement",
            event_type="goods_receipt.accepted",
            canonical_entity_type="goods_receipt",
            canonical_entity_id=po.id,
            product_id=valve.id,
            location_id=loc.id,
            sku="VALVE-42",
            source_connection_id=apex_conn.id,
            provider_key="generic-local-test-provider",
            collection_method="seed_demo",
            idempotency_key="demo:apex:proc:gr1",
            observation_at=now - timedelta(days=1),
            quantity=Decimal("10"),
            unit="ea",
            unit_price=Decimal("125.50"),
            currency="USD",
        )
        record_inventory_snapshot(
            db,
            organization_id=apex.id,
            product_id=valve.id,
            location_id=loc.id,
            sku="VALVE-42",
            on_hand_qty=Decimal("3"),
            reserved_qty=Decimal("0"),
            available_qty=Decimal("3"),
            unit="ea",
            source_connection_id=apex_conn.id,
            provider_key="generic-local-test-provider",
            collection_method="seed_demo",
            idempotency_key="demo:apex:snap:valve42:v1",
            observation_at=now - timedelta(hours=1),
        )

        # Governance & Ownership policies
        for ent_type, ai_ok, purposes, excl in (
            ("customer", False, [], ["email"]),
            ("product", True, ["demand_forecasting"], []),
        ):
            pol = db.execute(
                select(DataGovernancePolicy).where(
                    DataGovernancePolicy.organization_id == apex.id,
                    DataGovernancePolicy.entity_type == ent_type,
                )
            ).scalar_one_or_none()
            if pol is None:
                db.add(
                    DataGovernancePolicy(
                        organization_id=apex.id,
                        entity_type=ent_type,
                        sensitive_field_exclusions=excl,
                        retention_days=365,
                        audit_retention_days=730,
                        ai_processing_authorized=ai_ok,
                        ai_allowed_purposes=purposes,
                    )
                )

        own = db.execute(
            select(OwnershipPolicy).where(
                OwnershipPolicy.organization_id == apex.id,
                OwnershipPolicy.entity_type == "inventory_balance",
            )
        ).scalar_one_or_none()
        if own is None:
            db.add(
                OwnershipPolicy(
                    organization_id=apex.id,
                    entity_type="inventory_balance",
                    authoritative_connection_id=apex_conn.id,
                    strategy="authoritative_source",
                )
            )

        # 4. Northstar Retail (secondary active tenant)
        ns_manifest = _ensure_test_provider_manifest(db, northstar)
        ns_conn = _ensure_connection(db, org=northstar, manifest=ns_manifest, name="Northstar Test POS (Synthetic)")
        ns_prod = db.execute(
            select(Product).where(Product.organization_id == northstar.id, Product.sku == "NR-SKU-1")
        ).scalar_one_or_none()
        if ns_prod is None:
            ns_prod = Product(
                organization_id=northstar.id,
                sku="NR-SKU-1",
                name="Retail Barcode Scanner",
                uom="ea",
                unit_cost=Decimal("89.00"),
                currency="USD",
                status="active",
                provenance={"source": "seed_demo", "synthetic": True},
            )
            db.add(ns_prod)
            db.flush()
            record_inventory_snapshot(
                db,
                organization_id=northstar.id,
                product_id=ns_prod.id,
                sku="NR-SKU-1",
                on_hand_qty=Decimal("12"),
                reserved_qty=Decimal("2"),
                available_qty=Decimal("10"),
                unit="ea",
                source_connection_id=ns_conn.id,
                provider_key="generic-local-test-provider",
                collection_method="seed_demo",
                idempotency_key="demo:northstar:snap:nr1:v1",
                observation_at=now - timedelta(hours=1),
            )

        db.commit()
        return {
            "apex_org_id": str(apex.id),
            "northstar_org_id": str(northstar.id),
            "legacy_org_id": str(legacy.id),
        }


if __name__ == "__main__":
    result = seed_demo_data()
    print(f"Seeded demo tenants successfully: {result}")
