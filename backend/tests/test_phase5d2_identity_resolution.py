"""Phase 5D.2 Cross-Provider Identity Resolution Engine tests."""
from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory
from app.modules.canonical_model.models import (
    Contact,
    Customer,
    ExternalRecordLink,
    IdentityAmbiguity,
    InventoryBalance,
    Product,
    Vendor,
)
from app.modules.sync_engine.service import enqueue_sync_event, process_sync_event
from tests.test_module3_auth_manager import _create_conn_and_active_def


def _setup_two_connections(
    client: TestClient, test_provider_url: str, label: str
) -> tuple[dict[str, str], uuid.UUID, uuid.UUID, uuid.UUID]:
    headers, conn_1 = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name=f"{label}-C1"
    )
    me = client.get("/api/v1/auth/me", headers=headers).json()
    org_id = uuid.UUID(me["active_organization"]["id"])
    manifests = client.get("/api/v1/connectors", headers=headers).json()
    conn_2 = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": manifests[0]["id"],
            "name": f"{label}-C2",
            "auth_method": "api_key",
            "base_url": test_provider_url,
        },
    ).json()["id"]
    from app.modules.integration_engine.models import IntegrationConnection

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        for cid in (uuid.UUID(conn_1), uuid.UUID(conn_2)):
            conn_obj = db.get(IntegrationConnection, cid)
            if conn_obj is not None:
                conn_obj.extra_config = {**(conn_obj.extra_config or {}), "trusted_email_verification": True}
        from tests.conftest import ensure_test_field_mapping

        for cid in (conn_1, conn_2):
            for res_name, etype in (("products", "product"), ("vendors", "vendor")):
                ensure_test_field_mapping(
                    db,
                    organization_id=org_id,
                    connection_id=uuid.UUID(cid),
                    external_resource=res_name,
                    canonical_entity_type=etype,
                )
        db.commit()
    return headers, org_id, uuid.UUID(conn_1), uuid.UUID(conn_2)


def _sync_one(
    db,
    *,
    org_id: uuid.UUID,
    conn_id: uuid.UUID,
    resource: str,
    entity_type: str,
    ext_id: str,
    dedup_key: str,
    payload: dict,
):
    from tests.conftest import ensure_test_field_mapping

    ensure_test_field_mapping(
        db,
        organization_id=org_id,
        connection_id=conn_id,
        external_resource=resource,
        canonical_entity_type=entity_type,
    )
    ev, _ = enqueue_sync_event(
        db,
        organization_id=org_id,
        connection_id=conn_id,
        sync_run_id=None,
        source_mode="manual",
        external_resource=resource,
        canonical_entity_type=entity_type,
        external_record_id=ext_id,
        dedup_key=dedup_key,
        payload=payload,
    )
    db.commit()
    return process_sync_event(db, organization_id=org_id, sync_event_id=ev.id)


# ---------------------------------------------------------------------------
# A. Customer
# ---------------------------------------------------------------------------


def test_customer_verified_email_unverified_shared_and_code_rules(
    client: TestClient, test_provider_url: str
) -> None:
    _, org_id, conn_1, conn_2 = _setup_two_connections(client, test_provider_url, "CustRules")
    SessionLocal = get_session_factory()

    with SessionLocal() as db:
        # 1. Create Customer 1 via conn_1 with verified email
        res1 = _sync_one(
            db,
            org_id=org_id,
            conn_id=conn_1,
            resource="companies",
            entity_type="customer",
            ext_id="HS-100",
            dedup_key="c1",
            payload={
                "name": "Acme Industries",
                "email": "Billing@Acme.com",
                "extensions": {"email_verified": True},
            },
        )
        assert res1.status == "processed"

        # 2. Same customer across conn_2 with verified unique email (different case/spaces) -> matched!
        res2 = _sync_one(
            db,
            org_id=org_id,
            conn_id=conn_2,
            resource="res.partner",
            entity_type="customer",
            ext_id="ODOO-200",
            dedup_key="c2",
            payload={
                "name": "Acme Industries Ltd",
                "email": "  billing@acme.com ",
                "extensions": {"email_verified": True},
            },
        )
        assert res2.status == "processed"
        customers = db.execute(select(Customer).where(Customer.organization_id == org_id)).scalars().all()
        assert len(customers) == 1
        assert customers[0].email == "billing@acme.com"

        # 3. Unverified email on conn_2 for another external record -> ambiguous, NOT merged!
        res3 = _sync_one(
            db,
            org_id=org_id,
            conn_id=conn_2,
            resource="res.partner",
            entity_type="customer",
            ext_id="ODOO-201",
            dedup_key="c3",
            payload={"name": "Acme Imposter", "email": "billing@acme.com"},
        )
        assert res3.status == "awaiting_review"
        amb = db.execute(
            select(IdentityAmbiguity).where(
                IdentityAmbiguity.organization_id == org_id,
                IdentityAmbiguity.external_record_id == "ODOO-201",
            )
        ).scalar_one()
        assert amb.match_reason == "unverified_email_match"
        assert amb.status == "open"
        # Existing customer name must NOT be overwritten during ambiguity
        db.refresh(customers[0])
        assert customers[0].name == "Acme Industries Ltd"

        # 4. Different customer_codes do NOT match even with same email
        _sync_one(
            db,
            org_id=org_id,
            conn_id=conn_1,
            resource="companies",
            entity_type="customer",
            ext_id="HS-CODE-1",
            dedup_key="c4",
            payload={"customer_code": "CUST-A", "name": "Alpha", "email": "shared@corp.com"},
        )
        res5 = _sync_one(
            db,
            org_id=org_id,
            conn_id=conn_2,
            resource="res.partner",
            entity_type="customer",
            ext_id="ODOO-CODE-2",
            dedup_key="c5",
            payload={"customer_code": "CUST-B", "name": "Beta"},
        )
        assert res5.status == "processed"
        assert (
            db.execute(select(Customer).where(Customer.organization_id == org_id)).scalars().all().__len__()
            == 3
        )

        # 5. Shared verified email across multiple customers -> ambiguity
        db.add(
            Customer(
                organization_id=org_id,
                customer_code="CUST-C",
                name="Gamma",
                email="shared@corp.com",
            )
        )
        db.commit()
        res6 = _sync_one(
            db,
            org_id=org_id,
            conn_id=conn_2,
            resource="res.partner",
            entity_type="customer",
            ext_id="ODOO-SHARED",
            dedup_key="c6",
            payload={
                "name": "Shared Co",
                "email": "shared@corp.com",
                "extensions": {"email_verified": True},
            },
        )
        assert res6.status == "awaiting_review"
        amb_shared = db.execute(
            select(IdentityAmbiguity).where(
                IdentityAmbiguity.organization_id == org_id,
                IdentityAmbiguity.external_record_id == "ODOO-SHARED",
            )
        ).scalar_one()
        assert amb_shared.match_reason == "ambiguous_email_match"
        assert len(amb_shared.candidate_entity_ids) == 2


# ---------------------------------------------------------------------------
# B. Contact
# ---------------------------------------------------------------------------


def test_contact_email_verification_shared_and_customer_compatibility(
    client: TestClient, test_provider_url: str
) -> None:
    _, org_id, conn_1, conn_2 = _setup_two_connections(client, test_provider_url, "ContactRules")
    SessionLocal = get_session_factory()

    with SessionLocal() as db:
        # Two distinct customers on conn_1 and conn_2
        assert (
            _sync_one(
                db,
                org_id=org_id,
                conn_id=conn_1,
                resource="companies",
                entity_type="customer",
                ext_id="C-1",
                dedup_key="cc1",
                payload={"customer_code": "C-ONE", "name": "One Co"},
            ).status
            == "processed"
        )
        assert (
            _sync_one(
                db,
                org_id=org_id,
                conn_id=conn_2,
                resource="companies",
                entity_type="customer",
                ext_id="C-2",
                dedup_key="cc2",
                payload={"customer_code": "C-TWO", "name": "Two Co"},
            ).status
            == "processed"
        )

        # Contact 1 linked to C-1
        assert (
            _sync_one(
                db,
                org_id=org_id,
                conn_id=conn_1,
                resource="contacts",
                entity_type="contact",
                ext_id="CONT-1",
                dedup_key="ct1",
                payload={
                    "customer_ext_id": "C-1",
                    "full_name": "Jane Doe",
                    "email": "jane@example.com",
                    "extensions": {"email_verified": True},
                },
            ).status
            == "processed"
        )

        # Verified unique email match without conflicting customer -> matched!
        assert (
            _sync_one(
                db,
                org_id=org_id,
                conn_id=conn_2,
                resource="contacts",
                entity_type="contact",
                ext_id="CONT-2",
                dedup_key="ct2",
                payload={
                    "full_name": "Jane Doe",
                    "email": "JANE@example.com",
                    "job_title": "VP Ops",
                    "extensions": {"email_verified": True},
                },
            ).status
            == "processed"
        )
        assert len(db.execute(select(Contact).where(Contact.organization_id == org_id)).scalars().all()) == 1

        # Different known customer relationship prevents matching -> ambiguity!
        res_diff_cust = _sync_one(
            db,
            org_id=org_id,
            conn_id=conn_2,
            resource="contacts",
            entity_type="contact",
            ext_id="CONT-3",
            dedup_key="ct3",
            payload={
                "customer_ext_id": "C-2",
                "full_name": "Jane Doe",
                "email": "jane@example.com",
                "extensions": {"email_verified": True},
            },
        )
        assert res_diff_cust.status == "awaiting_review"

        # Unverified email does not match -> ambiguity!
        res_unv = _sync_one(
            db,
            org_id=org_id,
            conn_id=conn_2,
            resource="contacts",
            entity_type="contact",
            ext_id="CONT-4",
            dedup_key="ct4",
            payload={"full_name": "Jane Doe", "email": "jane@example.com"},
        )
        assert res_unv.status == "awaiting_review"

        # Shared email across two Contacts -> ambiguity!
        db.add(Contact(organization_id=org_id, full_name="Dup", email="dup@example.com"))
        db.add(Contact(organization_id=org_id, full_name="Dup 2", email="dup@example.com"))
        db.commit()
        res_shared = _sync_one(
            db,
            org_id=org_id,
            conn_id=conn_1,
            resource="contacts",
            entity_type="contact",
            ext_id="CONT-5",
            dedup_key="ct5",
            payload={"email": "dup@example.com", "extensions": {"email_verified": True}},
        )
        assert res_shared.status == "awaiting_review"


# ---------------------------------------------------------------------------
# C. Product
# ---------------------------------------------------------------------------


def test_product_sku_normalization_compatibility_and_no_fake_sku(
    client: TestClient, test_provider_url: str
) -> None:
    _, org_id, conn_1, conn_2 = _setup_two_connections(client, test_provider_url, "ProdRules")
    SessionLocal = get_session_factory()

    with SessionLocal() as db:
        # 1. Create product via conn_1
        assert (
            _sync_one(
                db,
                org_id=org_id,
                conn_id=conn_1,
                resource="products",
                entity_type="product",
                ext_id="42",
                dedup_key="p1",
                payload={
                    "sku": "  sku-bolt-10 ",
                    "name": "Steel Bolt M10",
                    "uom": "pcs",
                    "product_type": "storable",
                    "extensions": {"template_id": "TMPL-10"},
                },
            ).status
            == "processed"
        )

        # 2. Normalized SKU match across conn_2 -> matched!
        assert (
            _sync_one(
                db,
                org_id=org_id,
                conn_id=conn_2,
                resource="Item",
                entity_type="product",
                ext_id="ITEM-999",
                dedup_key="p2",
                payload={"sku": "SKU-BOLT-10", "name": "Bolt M10", "uom": "PCS"},
            ).status
            == "processed"
        )
        prods = db.execute(select(Product).where(Product.organization_id == org_id)).scalars().all()
        assert len(prods) == 1
        assert prods[0].sku == "SKU-BOLT-10"

        # 3. UoM mismatch -> ambiguity!
        res_uom = _sync_one(
            db,
            org_id=org_id,
            conn_id=conn_2,
            resource="Item",
            entity_type="product",
            ext_id="ITEM-UOM",
            dedup_key="p3",
            payload={"sku": "SKU-BOLT-10", "name": "Bolt Box", "uom": "BOX"},
        )
        assert res_uom.status == "awaiting_review"

        # 4. Variant/template mismatch -> ambiguity!
        res_var = _sync_one(
            db,
            org_id=org_id,
            conn_id=conn_2,
            resource="Item",
            entity_type="product",
            ext_id="ITEM-VAR",
            dedup_key="p4",
            payload={
                "sku": "SKU-BOLT-10",
                "name": "Bolt Variant",
                "uom": "PCS",
                "extensions": {"template_id": "TMPL-99"},
            },
        )
        assert res_var.status == "awaiting_review"

        # 5. Missing SKU -> deferred, NO fake SKU created!
        res_nosku = _sync_one(
            db,
            org_id=org_id,
            conn_id=conn_2,
            resource="Item",
            entity_type="product",
            ext_id="999888",
            dedup_key="p5",
            payload={"name": "Steel Bolt M10"},  # same name, no SKU!
        )
        assert res_nosku.status == "awaiting_review"
        assert (
            db.execute(select(Product).where(Product.organization_id == org_id, Product.sku == "999888"))
            .scalars()
            .first()
            is None
        )

        # 6. Same numeric external_record_id "42" on conn_2 with different SKU -> separate product, NO false match!
        assert (
            _sync_one(
                db,
                org_id=org_id,
                conn_id=conn_2,
                resource="products",
                entity_type="product",
                ext_id="42",
                dedup_key="p6",
                payload={"sku": "SKU-OTHER-42", "name": "Other Item"},
            ).status
            == "processed"
        )
        assert len(db.execute(select(Product).where(Product.organization_id == org_id)).scalars().all()) == 2


# ---------------------------------------------------------------------------
# D. Vendor
# ---------------------------------------------------------------------------


def test_vendor_code_tax_id_email_and_no_raw_ext_id(
    client: TestClient, test_provider_url: str
) -> None:
    _, org_id, conn_1, conn_2 = _setup_two_connections(client, test_provider_url, "VendorRules")
    SessionLocal = get_session_factory()

    with SessionLocal() as db:
        assert (
            _sync_one(
                db,
                org_id=org_id,
                conn_id=conn_1,
                resource="suppliers",
                entity_type="vendor",
                ext_id="SUP-1",
                dedup_key="v1",
                payload={
                    "vendor_code": " vend-001 ",
                    "name": "Global Supply",
                    "contact_email": "ap@globalsupply.com",
                    "extensions": {"tax_id": "US-99-12345"},
                },
            ).status
            == "processed"
        )

        # Normalized vendor_code match across conn_2
        assert (
            _sync_one(
                db,
                org_id=org_id,
                conn_id=conn_2,
                resource="res.partner",
                entity_type="vendor",
                ext_id="ODOO-V1",
                dedup_key="v2",
                payload={"vendor_code": "VEND-001", "name": "Global Supply Inc"},
            ).status
            == "processed"
        )
        vendors = db.execute(select(Vendor).where(Vendor.organization_id == org_id)).scalars().all()
        assert len(vendors) == 1
        assert vendors[0].vendor_code == "VEND-001"

        # Verified tax_id match when vendor_code is absent
        assert (
            _sync_one(
                db,
                org_id=org_id,
                conn_id=conn_2,
                resource="res.partner",
                entity_type="vendor",
                ext_id="ODOO-V2",
                dedup_key="v3",
                payload={
                    "name": "Global Supply Tax Match",
                    "extensions": {"tax_id": "us-99-12345", "tax_id_verified": True},
                },
            ).status
            == "processed"
        )
        assert len(db.execute(select(Vendor).where(Vendor.organization_id == org_id)).scalars().all()) == 1

        # Unverified email does NOT match -> ambiguity!
        res_unv = _sync_one(
            db,
            org_id=org_id,
            conn_id=conn_2,
            resource="res.partner",
            entity_type="vendor",
            ext_id="ODOO-V3",
            dedup_key="v4",
            payload={"name": "Global Supply", "contact_email": "ap@globalsupply.com"},
        )
        assert res_unv.status == "awaiting_review"

        # Missing vendor_code & no verified match -> deferred, NEVER uses external_record_id!
        res_nocode = _sync_one(
            db,
            org_id=org_id,
            conn_id=conn_2,
            resource="res.partner",
            entity_type="vendor",
            ext_id="RAW-V-999",
            dedup_key="v5",
            payload={"name": "Global Supply"},  # name alone never matches
        )
        assert res_nocode.status == "awaiting_review"
        assert (
            db.execute(select(Vendor).where(Vendor.organization_id == org_id, Vendor.vendor_code == "RAW-V-999"))
            .scalars()
            .first()
            is None
        )


# ---------------------------------------------------------------------------
# E. Cross-Cutting: Fast Path, Ambiguity Dedup, Idempotency, Ownership, Concurrency
# ---------------------------------------------------------------------------


def test_cross_cutting_idempotency_dedup_ownership_and_inventory(
    client: TestClient, test_provider_url: str
) -> None:
    headers, org_id, conn_1, conn_2 = _setup_two_connections(client, test_provider_url, "CrossCut")
    # Protect Product.name via authoritative_source = conn_1
    assert (
        client.put(
            "/api/v1/ownership/policies",
            headers=headers,
            json={
                "entity_type": "product",
                "field_name": "name",
                "strategy": "authoritative_source",
                "authoritative_connection_id": str(conn_1),
            },
        ).status_code
        == 200
    )

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        # Ambiguity deduplication + repeated event idempotency
        ev_amb, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_1,
            sync_run_id=None,
            source_mode="manual",
            external_resource="products",
            canonical_entity_type="product",
            external_record_id="NO-SKU-1",
            dedup_key="cc-nosku-1",
            payload={"name": "No SKU Product"},
        )
        db.commit()
        r1 = process_sync_event(db, organization_id=org_id, sync_event_id=ev_amb.id)
        r2 = process_sync_event(db, organization_id=org_id, sync_event_id=ev_amb.id)
        assert r1.status == "awaiting_review"
        assert r2.status == "awaiting_review"
        open_ambs = (
            db.execute(
                select(IdentityAmbiguity).where(
                    IdentityAmbiguity.organization_id == org_id,
                    IdentityAmbiguity.external_record_id == "NO-SKU-1",
                    IdentityAmbiguity.status == "open",
                )
            )
            .scalars()
            .all()
        )
        assert len(open_ambs) == 1

        # Ownership preserved across cross-provider SKU match
        assert (
            _sync_one(
                db,
                org_id=org_id,
                conn_id=conn_1,
                resource="products",
                entity_type="product",
                ext_id="P-OWN-1",
                dedup_key="cc-p1",
                payload={"sku": "OWN-SKU-1", "name": "Authoritative Name"},
            ).status
            == "processed"
        )
        assert (
            _sync_one(
                db,
                org_id=org_id,
                conn_id=conn_2,
                resource="products",
                entity_type="product",
                ext_id="P-OWN-2",
                dedup_key="cc-p2",
                payload={"sku": "own-sku-1", "name": "Attempted Overwrite"},
            ).status
            == "processed"
        )
        prod = db.execute(select(Product).where(Product.organization_id == org_id, Product.sku == "OWN-SKU-1")).scalar_one()
        assert prod.name == "Authoritative Name"
        links = (
            db.execute(
                select(ExternalRecordLink).where(
                    ExternalRecordLink.organization_id == org_id,
                    ExternalRecordLink.canonical_entity_id == prod.id,
                )
            )
            .scalars()
            .all()
        )
        assert len(links) == 2

        # Inventory materialization via ExternalRecordLink for product_ext_id works cleanly
        assert (
            _sync_one(
                db,
                org_id=org_id,
                conn_id=conn_1,
                resource="inventory",
                entity_type="inventory_balance",
                ext_id="INV-CC-1",
                dedup_key="cc-inv-1",
                payload={
                    "product_ext_id": "P-OWN-1",
                    "location_code": "WH-1",
                    "on_hand_qty": 50,
                    "reserved_qty": 5,
                    "available_qty": 45,
                },
            ).status
            == "processed"
        )
        bal = db.execute(select(InventoryBalance).where(InventoryBalance.organization_id == org_id)).scalar_one()
        assert bal.product_id == prod.id


def test_concurrent_product_and_vendor_imports_resolve_single_canonical_record(
    client: TestClient, test_provider_url: str
) -> None:
    _, org_id, conn_1, conn_2 = _setup_two_connections(client, test_provider_url, "Concurrent")
    SessionLocal = get_session_factory()

    with SessionLocal() as db:
        ev_p1, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_1,
            sync_run_id=None,
            source_mode="manual",
            external_resource="products",
            canonical_entity_type="product",
            external_record_id="CONC-P1",
            dedup_key="conc-p1",
            payload={"sku": "CONC-SKU-1", "name": "Concurrent Widget", "uom": "PCS"},
        )
        ev_p2, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_2,
            sync_run_id=None,
            source_mode="manual",
            external_resource="products",
            canonical_entity_type="product",
            external_record_id="CONC-P2",
            dedup_key="conc-p2",
            payload={"sku": "  conc-sku-1 ", "name": "Concurrent Widget", "uom": "pcs"},
        )
        ev_v1, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_1,
            sync_run_id=None,
            source_mode="manual",
            external_resource="vendors",
            canonical_entity_type="vendor",
            external_record_id="CONC-V1",
            dedup_key="conc-v1",
            payload={"vendor_code": "CONC-VEND-1", "name": "Concurrent Supplier"},
        )
        ev_v2, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_2,
            sync_run_id=None,
            source_mode="manual",
            external_resource="vendors",
            canonical_entity_type="vendor",
            external_record_id="CONC-V2",
            dedup_key="conc-v2",
            payload={"vendor_code": " conc-vend-1 ", "name": "Concurrent Supplier"},
        )
        db.commit()
        ids = (ev_p1.id, ev_p2.id, ev_v1.id, ev_v2.id)

    def _run_event(ev_id: uuid.UUID) -> str:
        with SessionLocal() as thread_db:
            return process_sync_event(thread_db, organization_id=org_id, sync_event_id=ev_id).status

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(_run_event, ids))

    assert all(s == "processed" for s in statuses)

    with SessionLocal() as db:
        prods = db.execute(select(Product).where(Product.organization_id == org_id, Product.sku == "CONC-SKU-1")).scalars().all()
        vendors = db.execute(select(Vendor).where(Vendor.organization_id == org_id, Vendor.vendor_code == "CONC-VEND-1")).scalars().all()
        assert len(prods) == 1
        assert len(vendors) == 1
        p_links = db.execute(
            select(ExternalRecordLink).where(
                ExternalRecordLink.organization_id == org_id,
                ExternalRecordLink.canonical_entity_id == prods[0].id,
            )
        ).scalars().all()
        v_links = db.execute(
            select(ExternalRecordLink).where(
                ExternalRecordLink.organization_id == org_id,
                ExternalRecordLink.canonical_entity_id == vendors[0].id,
            )
        ).scalars().all()
        assert len(p_links) == 2
        assert len(v_links) == 2
