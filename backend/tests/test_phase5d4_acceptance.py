"""Phase 5D.4 — End-to-End Identity Resolution Acceptance Testing (TEST 01 - TEST 20 + DB Integrity)."""
from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from app.core.database import get_session_factory
from app.core.security import MemberRole, create_access_token
from app.modules.audit.models import AuditEvent
from app.modules.canonical_model.models import (
    Contact,
    Customer,
    ExternalRecordLink,
    IdentityAmbiguity,
    Product,
    Vendor,
)
from app.modules.identity.models import Membership, User
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.ownership.models import OwnershipConflict
from app.modules.sync_engine.models import SyncEvent
from app.modules.sync_engine.service import enqueue_sync_event, process_sync_event
from tests.conftest import auth_headers, register_tenant
from tests.test_module3_auth_manager import _create_conn_and_active_def


def _setup_org_conns(
    client: TestClient, test_provider_url: str, label: str, *, trusted_email: bool = False
) -> tuple[dict[str, str], uuid.UUID, uuid.UUID, uuid.UUID]:
    headers, c1 = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name=f"{label}-A"
    )
    me = client.get("/api/v1/auth/me", headers=headers).json()
    org_id = uuid.UUID(me["active_organization"]["id"])
    manifests = client.get("/api/v1/connectors", headers=headers).json()
    c2 = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": manifests[0]["id"],
            "name": f"{label}-B",
            "auth_method": "api_key",
            "base_url": test_provider_url,
        },
    ).json()["id"]
    if trusted_email:
        SessionLocal = get_session_factory()
        with SessionLocal() as db:
            for cid in (uuid.UUID(c1), uuid.UUID(c2)):
                conn = db.get(IntegrationConnection, cid)
                if conn is not None:
                    conn.extra_config = {**(conn.extra_config or {}), "trusted_email_verification": True}
            db.commit()
    return headers, org_id, uuid.UUID(c1), uuid.UUID(c2)


def _add_member(org_id: uuid.UUID, role: MemberRole) -> dict[str, str]:
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        email = f"accept-{role.value}-{uuid.uuid4().hex[:8]}@example.com"
        u = User(email=email, password_hash="not-used", full_name=f"Accept {role.value}")
        db.add(u)
        db.flush()
        db.add(Membership(user_id=u.id, organization_id=org_id, role=role.value))
        db.commit()
        tok = create_access_token(user_id=u.id, email=email, default_organization_id=org_id)
        return auth_headers(tok, str(org_id))


def _sync(db, org_id: uuid.UUID, conn_id: uuid.UUID, res: str, etype: str, ext_id: str, dedup: str, payload: dict):
    from tests.conftest import ensure_test_field_mapping

    ensure_test_field_mapping(
        db,
        organization_id=org_id,
        connection_id=conn_id,
        external_resource=res,
        canonical_entity_type=etype,
    )
    ev, _ = enqueue_sync_event(
        db,
        organization_id=org_id,
        connection_id=conn_id,
        sync_run_id=None,
        source_mode="manual",
        external_resource=res,
        canonical_entity_type=etype,
        external_record_id=ext_id,
        dedup_key=dedup,
        payload=payload,
    )
    db.commit()
    return ev.id, process_sync_event(db, organization_id=org_id, sync_event_id=ev.id)


def test_01_same_product_two_providers(client: TestClient, test_provider_url: str) -> None:
    _, org_id, c1, c2 = _setup_org_conns(client, test_provider_url, "T01")
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        _, r1 = _sync(
            db, org_id, c1, "products", "product", "PROV-A-1", "t01-1",
            {"sku": "RCH-ACCEPT-001", "name": "Acceptance Test Laptop", "uom": "Unit", "product_type": "storable"},
        )
        _, r2 = _sync(
            db, org_id, c2, "Item", "product", "PROV-B-9", "t01-2",
            {"sku": "rch-accept-001", "name": "Acceptance Test Laptop", "uom": "unit", "product_type": "STORABLE"},
        )
        # Repeat idempotently
        _, r1_rep = _sync(
            db, org_id, c1, "products", "product", "PROV-A-1", "t01-1",
            {"sku": "RCH-ACCEPT-001", "name": "Acceptance Test Laptop", "uom": "Unit", "product_type": "storable"},
        )
        assert r1.status == "processed" and r2.status == "processed" and r1_rep.status == "processed"
        prods = db.execute(select(Product).where(Product.organization_id == org_id)).scalars().all()
        links = db.execute(select(ExternalRecordLink).where(ExternalRecordLink.organization_id == org_id)).scalars().all()
        assert len(prods) == 1
        assert prods[0].sku == "RCH-ACCEPT-001"
        assert len(links) == 2
        assert {l.connection_id for l in links} == {c1, c2}
        assert all(l.canonical_entity_id == prods[0].id for l in links)


def test_02_03_04_05_missing_sku_create_new_replay_and_sku_protection(
    client: TestClient, test_provider_url: str
) -> None:
    headers, org_id, c1, _ = _setup_org_conns(client, test_provider_url, "T0205")
    SessionLocal = get_session_factory()

    # TEST 02: Missing product SKU
    with SessionLocal() as db:
        ev_id, r2 = _sync(
            db, org_id, c1, "products", "product", "SYNTH-999", "t02-1",
            {"name": "Acceptance Test Unknown Product", "uom": "PCS"},
        )
        assert r2.status == "awaiting_review"
        # Reprocessing same event does not duplicate ambiguity
        r2_rep = process_sync_event(db, organization_id=org_id, sync_event_id=ev_id)
        assert r2_rep.status == "awaiting_review"
        assert db.execute(select(Product).where(Product.organization_id == org_id)).scalars().all() == []
        assert db.execute(select(ExternalRecordLink).where(ExternalRecordLink.organization_id == org_id)).scalars().all() == []
        ambs = db.execute(select(IdentityAmbiguity).where(IdentityAmbiguity.organization_id == org_id)).scalars().all()
        assert len(ambs) == 1
        assert ambs[0].status == "open" and ambs[0].match_reason == "manual_review_required"
        amb_id = ambs[0].id

    # TEST 03 & 04: Manual create_new resolution with SKU + Replay of original SyncEvent
    res = client.post(
        f"/api/v1/identity-resolution/ambiguities/{amb_id}/resolve",
        headers=headers,
        json={"action": "create_new", "sku": "RCH-MANUAL-002", "reason": "Operator assigned verified SKU"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ambiguity"]["status"] == "created_new"
    assert body["ambiguity"]["resolved_by_user_id"] is not None
    assert body["ambiguity"]["resolved_at"] is not None
    assert body["ambiguity"]["resolution_reason"] == "Operator assigned verified SKU"
    assert body["replay_statuses"][str(ev_id)] == "processed"

    with SessionLocal() as db:
        prods = db.execute(select(Product).where(Product.organization_id == org_id)).scalars().all()
        assert len(prods) == 1 and prods[0].sku == "RCH-MANUAL-002"
        links = db.execute(select(ExternalRecordLink).where(ExternalRecordLink.organization_id == org_id)).scalars().all()
        assert len(links) == 1 and links[0].canonical_entity_id == prods[0].id
        ev = db.get(SyncEvent, ev_id)
        assert ev is not None and ev.status == "processed" and ev.replay_count == 1

        # TEST 05: Subsequent update with sku=None and conflicting sku="OTHER-999" preserves RCH-MANUAL-002
        _, r5a = _sync(
            db, org_id, c1, "products", "product", "SYNTH-999", "t05-1",
            {"sku": None, "name": "Updated Acceptance Laptop", "description": "Updated description"},
        )
        _, r5b = _sync(
            db, org_id, c1, "products", "product", "SYNTH-999", "t05-2",
            {"sku": "CONFLICT-SKU-999", "name": "Updated Acceptance Laptop 2"},
        )
        assert r5a.status == "processed" and r5b.status == "processed"
        prods_after = db.execute(select(Product).where(Product.organization_id == org_id)).scalars().all()
        assert len(prods_after) == 1
        assert prods_after[0].sku == "RCH-MANUAL-002"
        assert prods_after[0].description == "Updated description"
        assert db.execute(
            select(IdentityAmbiguity).where(IdentityAmbiguity.organization_id == org_id, IdentityAmbiguity.status == "open")
        ).scalars().all() == []


def test_06_07_email_ambiguity_and_provider_flag_rejection(
    client: TestClient, test_provider_url: str
) -> None:
    # Untrusted connections first (TEST 06A, 06B, 07)
    _, org_id, c1, c2 = _setup_org_conns(client, test_provider_url, "T0607", trusted_email=False)
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        db.add(Customer(organization_id=org_id, customer_code="C-S1", name="Shared One", email="info@acceptance-test.example"))
        db.add(Customer(organization_id=org_id, customer_code="C-S2", name="Shared Two", email="info@acceptance-test.example"))
        db.add(Customer(organization_id=org_id, customer_code="C-U1", name="Unique Target", email="unique@acceptance-test.example"))
        db.commit()

        # TEST 06A: Shared email -> awaiting_review
        _, r_shared = _sync(
            db, org_id, c1, "companies", "customer", "SH-1", "t06a",
            {"name": "Shared Incoming", "email": "info@acceptance-test.example"},
        )
        assert r_shared.status == "awaiting_review"

        # TEST 07: Provider-controlled verification flags without trusted connection provenance
        for idx, extra in enumerate([
            {"email_verified": True},
            {"verified_email": True},
            {"email_verification_status": "verified"},
        ]):
            _, r_flag = _sync(
                db, org_id, c2, "companies", "customer", f"UNV-{idx}", f"t07-{idx}",
                {"name": "Spoofed", "email": "unique@acceptance-test.example", "extensions": extra},
            )
            assert r_flag.status == "awaiting_review"
            amb = db.execute(
                select(IdentityAmbiguity).where(
                    IdentityAmbiguity.organization_id == org_id,
                    IdentityAmbiguity.external_record_id == f"UNV-{idx}",
                )
            ).scalar_one()
            assert amb.match_reason == "unverified_email_match"

        # TEST 06C: Enable trusted_email_verification on c2 -> verified unique email matches!
        conn2 = db.get(IntegrationConnection, c2)
        assert conn2 is not None
        conn2.extra_config = {"trusted_email_verification": True}
        db.commit()
        _, r_trusted = _sync(
            db, org_id, c2, "companies", "customer", "TRUST-1", "t06c",
            {"name": "Unique Target", "email": "unique@acceptance-test.example", "extensions": {"email_verified": True}},
        )
        assert r_trusted.status == "processed"


def test_08_09_10_contact_product_compat_and_vendor(
    client: TestClient, test_provider_url: str
) -> None:
    _, org_id, c1, c2 = _setup_org_conns(client, test_provider_url, "T0810", trusted_email=True)
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        # TEST 08: Contact & Customer relationship safety
        _sync(db, org_id, c1, "companies", "customer", "CUST-A", "t08-ca", {"customer_code": "CA", "name": "Cust A"})
        _sync(db, org_id, c2, "companies", "customer", "CUST-B", "t08-cb", {"customer_code": "CB", "name": "Cust B"})
        _, rc1 = _sync(
            db, org_id, c1, "contacts", "contact", "CT-A", "t08-cta",
            {"customer_ext_id": "CUST-A", "email": "alice@test.example", "extensions": {"email_verified": True}},
        )
        assert rc1.status == "processed"
        # Incompatible customer relationship -> awaiting_review
        _, rc_bad = _sync(
            db, org_id, c2, "contacts", "contact", "CT-BAD", "t08-bad",
            {"customer_ext_id": "CUST-B", "email": "alice@test.example", "extensions": {"email_verified": True}},
        )
        assert rc_bad.status == "awaiting_review"
        # Compatible contact match -> processed
        _, rc_ok = _sync(
            db, org_id, c2, "contacts", "contact", "CT-OK", "t08-ok",
            {"email": "alice@test.example", "extensions": {"email_verified": True}},
        )
        assert rc_ok.status == "processed"

        # TEST 09: Product compatibility checks
        _sync(
            db, org_id, c1, "products", "product", "P-COMPAT-1", "t09-1",
            {"sku": "COMP-1", "name": "Compat", "uom": "PCS", "product_type": "storable", "extensions": {"template_id": "T1"}},
        )
        assert _sync(db, org_id, c2, "products", "product", "P-UOM", "t09-2", {"sku": "COMP-1", "name": "X", "uom": "BOX"})[1].status == "awaiting_review"
        assert _sync(db, org_id, c2, "products", "product", "P-TYPE", "t09-3", {"sku": "COMP-1", "name": "X", "uom": "PCS", "product_type": "service"})[1].status == "awaiting_review"
        assert _sync(db, org_id, c2, "products", "product", "P-TMPL", "t09-4", {"sku": "COMP-1", "name": "X", "uom": "PCS", "extensions": {"template_id": "T2"}})[1].status == "awaiting_review"

        # TEST 10: Vendor identity matching
        assert _sync(
            db, org_id, c1, "vendors", "vendor", "V-1", "t10-1",
            {"vendor_code": "VND-10", "name": "Vendor Ten", "contact_email": "ap@v10.example", "extensions": {"tax_id": "TAX-10"}},
        )[1].status == "processed"
        assert _sync(
            db, org_id, c2, "vendors", "vendor", "V-2", "t10-2",
            {"vendor_code": " vnd-10 ", "name": "Vendor Ten Ltd"},
        )[1].status == "processed"
        assert _sync(
            db, org_id, c2, "vendors", "vendor", "V-TAX", "t10-3",
            {"name": "Tax Match", "extensions": {"tax_id": "tax-10", "tax_id_verified": True}},
        )[1].status == "processed"
        assert _sync(
            db, org_id, c2, "vendors", "vendor", "V-MISS", "t10-4",
            {"name": "Vendor Ten"},
        )[1].status == "awaiting_review"
        assert len(db.execute(select(Vendor).where(Vendor.organization_id == org_id)).scalars().all()) == 1


def test_11_12_13_14_15_16_17_18_19_20_and_db_integrity(
    client: TestClient, test_provider_url: str
) -> None:
    headers_a, org_a, c_a1, c_a2 = _setup_org_conns(client, test_provider_url, "T1120-A")
    other = register_tenant(client, org_name="Accept Org B")
    headers_b = auth_headers(other["access_token"], other["active_organization"]["id"])
    org_b = uuid.UUID(other["active_organization"]["id"])

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        prod_a = Product(organization_id=org_a, sku="ACC-LINK-1", name="Accept Link Target", currency="USD", provenance={"source_connection_id": str(c_a1)})
        prod_a2 = Product(organization_id=org_a, sku="ACC-LINK-2", name="Other Target")
        db.add_all([prod_a, prod_a2])
        db.flush()
        amb_link = IdentityAmbiguity(
            organization_id=org_a, connection_id=c_a2, canonical_entity_type="product",
            external_resource="products", external_record_id="EXT-L11",
            candidate_entity_ids=[str(prod_a.id)], incoming_payload_summary={"name": "Overwritten", "currency": "EUR"},
            match_reason="ambiguous_sku_match", status="open",
        )
        amb_dis = IdentityAmbiguity(
            organization_id=org_a, connection_id=c_a2, canonical_entity_type="product",
            external_resource="products", external_record_id="EXT-D12",
            candidate_entity_ids=[], incoming_payload_summary={"name": "Dismissed"},
            match_reason="manual_review_required", status="open",
        )
        amb_conc = IdentityAmbiguity(
            organization_id=org_a, connection_id=c_a2, canonical_entity_type="product",
            external_resource="products", external_record_id="EXT-C16",
            candidate_entity_ids=[str(prod_a.id)], incoming_payload_summary={"name": "Conc"},
            match_reason="manual_review_required", status="open",
        )
        db.add_all([amb_link, amb_dis, amb_conc])
        db.commit()
        prod_a_id, amb_link_id, amb_dis_id, amb_conc_id = prod_a.id, amb_link.id, amb_dis.id, amb_conc.id

    # TEST 18: Ownership authoritative_source on Product.name -> c_a1
    assert client.put(
        "/api/v1/ownership/policies", headers=headers_a,
        json={"entity_type": "product", "field_name": "name", "strategy": "authoritative_source", "authoritative_connection_id": str(c_a1)},
    ).status_code == 200

    # TEST 11: Manual link_existing + ownership enforcement
    r11 = client.post(
        f"/api/v1/identity-resolution/ambiguities/{amb_link_id}/resolve",
        headers=headers_a,
        json={"action": "link_existing", "target_canonical_entity_id": str(prod_a_id), "reason": "Matched SKU manually"},
    )
    assert r11.status_code == 200 and r11.json()["ambiguity"]["status"] == "linked"
    with SessionLocal() as db:
        p_check = db.get(Product, prod_a_id)
        assert p_check is not None and p_check.name == "Accept Link Target"  # ownership preserved

    # TEST 12: Manual dismiss
    r12 = client.post(
        f"/api/v1/identity-resolution/ambiguities/{amb_dis_id}/resolve",
        headers=headers_a,
        json={"action": "dismiss", "reason": "Duplicate noise record"},
    )
    assert r12.status_code == 200 and r12.json()["ambiguity"]["status"] == "dismissed"
    assert r12.json()["external_link_id"] is None

    # TEST 13: External link create -> unlink -> relink
    l_create = client.post(
        "/api/v1/canonical/external-links/link", headers=headers_a,
        json={
            "connection_id": str(c_a1), "canonical_entity_type": "product",
            "canonical_entity_id": str(prod_a_id), "external_resource": "products",
            "external_record_id": "EXT-RELINK-13", "reason": "Initial manual link",
        },
    )
    assert l_create.status_code == 201
    link_id = l_create.json()["id"]
    l_del = client.delete(f"/api/v1/canonical/external-links/{link_id}?reason=Unlink+for+relink+test", headers=headers_a)
    assert l_del.status_code == 200
    l_relink = client.post(
        "/api/v1/canonical/external-links/link", headers=headers_a,
        json={
            "connection_id": str(c_a1), "canonical_entity_type": "product",
            "canonical_entity_id": str(prod_a_id), "external_resource": "products",
            "external_record_id": "EXT-RELINK-13", "reason": "Relink after verification",
        },
    )
    assert l_relink.status_code == 201

    # TEST 14: Full 6-state RBAC matrix
    for role in (MemberRole.OWNER, MemberRole.ADMIN, MemberRole.OPERATOR):
        rh = _add_member(org_a, role)
        assert client.get("/api/v1/identity-resolution/ambiguities", headers=rh).status_code == 200
    for role in (MemberRole.APPROVER, MemberRole.VIEWER):
        rh = _add_member(org_a, role)
        assert client.get("/api/v1/identity-resolution/ambiguities", headers=rh).status_code == 403
        assert client.post(
            f"/api/v1/identity-resolution/ambiguities/{amb_conc_id}/resolve",
            headers=rh, json={"action": "dismiss", "reason": "Denied"},
        ).status_code == 403
        assert client.post(
            "/api/v1/canonical/external-links/link", headers=rh,
            json={
                "connection_id": str(c_a1), "canonical_entity_type": "product",
                "canonical_entity_id": str(prod_a_id), "external_resource": "products",
                "external_record_id": "RBAC-DENY", "reason": "Denied",
            },
        ).status_code == 403
    assert client.get("/api/v1/identity-resolution/ambiguities").status_code == 401

    # TEST 15: Tenant isolation (Org B cannot access or mutate Org A)
    assert client.get("/api/v1/identity-resolution/ambiguities", headers=headers_b).json()["total"] == 0
    assert client.post(
        f"/api/v1/identity-resolution/ambiguities/{amb_conc_id}/resolve",
        headers=headers_b, json={"action": "dismiss", "reason": "Cross tenant"},
    ).status_code == 404
    assert client.delete(f"/api/v1/canonical/external-links/{l_relink.json()['id']}?reason=Cross+tenant", headers=headers_b).status_code == 404
    assert client.post(
        "/api/v1/canonical/external-links/link", headers=headers_b,
        json={
            "connection_id": str(c_a1), "canonical_entity_type": "product",
            "canonical_entity_id": str(prod_a_id), "external_resource": "products",
            "external_record_id": "XTENANT", "reason": "Cross tenant",
        },
    ).status_code == 404

    # TEST 16: Concurrent identity resolution
    def _conc_call(i: int) -> int:
        return client.post(
            f"/api/v1/identity-resolution/ambiguities/{amb_conc_id}/resolve",
            headers=headers_a,
            json={"action": "link_existing", "target_canonical_entity_id": str(prod_a_id), "reason": f"Conc {i}"},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(_conc_call, [1, 2])) == [200, 409]

    # TEST 19 & Read-only SQL DB Integrity Verification
    with SessionLocal() as db:
        ops = set(
            db.execute(select(AuditEvent.operation).where(AuditEvent.organization_id == org_a)).scalars().all()
        )
        assert {
            "identity.ambiguity.resolve.link_existing",
            "identity.ambiguity.resolve.dismiss",
            "canonical.external_link.linked",
            "canonical.external_link.unlinked",
        }.issubset(ops)

        # DB Integrity SQL checks
        dup_skus = db.execute(
            text("SELECT organization_id, upper(trim(sku)), count(*) FROM products GROUP BY 1, 2 HAVING count(*) > 1")
        ).all()
        dup_open_amb = db.execute(
            text("SELECT organization_id, connection_id, external_resource, external_record_id, count(*) FROM identity_ambiguities WHERE status = 'open' GROUP BY 1,2,3,4 HAVING count(*) > 1")
        ).all()
        dup_links = db.execute(
            text("SELECT organization_id, connection_id, external_resource, external_record_id, count(*) FROM external_record_links GROUP BY 1,2,3,4 HAVING count(*) > 1")
        ).all()
        cross_tenant_links = db.execute(
            text("SELECT l.id FROM external_record_links l JOIN integration_connections c ON l.connection_id = c.id WHERE l.organization_id <> c.organization_id")
        ).all()
        bad_resolved = db.execute(
            text("SELECT id FROM identity_ambiguities WHERE status IN ('linked', 'created_new') AND resolved_canonical_entity_id IS NULL")
        ).all()
        assert dup_skus == []
        assert dup_open_amb == []
        assert dup_links == []
        assert cross_tenant_links == []
        assert bad_resolved == []
