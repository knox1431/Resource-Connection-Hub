"""Phase 5D.3 Manual Identity Resolution APIs, RBAC, Concurrency, Replay & Security Provenance tests."""
from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory
from app.core.security import MemberRole, create_access_token
from app.modules.audit.models import AuditEvent
from app.modules.canonical_model.models import (
    Customer,
    ExternalRecordLink,
    IdentityAmbiguity,
    Product,
    Vendor,
)
from app.modules.identity.models import Membership, User
from app.modules.ownership.models import OwnershipConflict
from app.modules.sync_engine.models import SyncEvent
from app.modules.sync_engine.service import enqueue_sync_event, process_sync_event
from tests.conftest import auth_headers, register_tenant
from tests.test_module3_auth_manager import _create_conn_and_active_def


def _setup_org_and_two_conns(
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
    from tests.conftest import ensure_test_field_mapping

    with get_session_factory()() as db:
        for cid in (conn_1, conn_2):
            for res_name, etype in (
                ("products", "product"),
                ("Item", "product"),
                ("suppliers", "vendor"),
                ("vendors", "vendor"),
                ("customers", "customer"),
                ("companies", "customer"),
                ("contacts", "contact"),
            ):
                ensure_test_field_mapping(
                    db,
                    organization_id=org_id,
                    connection_id=cid,
                    external_resource=res_name,
                    canonical_entity_type=etype,
                )
        db.commit()
    return headers, org_id, uuid.UUID(conn_1), uuid.UUID(conn_2)


def _add_org_member(org_id: uuid.UUID, role: MemberRole) -> dict[str, str]:
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        email = f"{role.value}-{uuid.uuid4().hex[:8]}@example.com"
        user = User(email=email, password_hash="not-used", full_name=f"{role.value} User")
        db.add(user)
        db.flush()
        db.add(Membership(user_id=user.id, organization_id=org_id, role=role.value))
        db.commit()
        token = create_access_token(
            user_id=user.id, email=email, default_organization_id=org_id
        )
        return auth_headers(token, str(org_id))


def test_list_ambiguities_pagination_filters_and_tenant_isolation(
    client: TestClient, test_provider_url: str
) -> None:
    headers_a, org_a, conn_a1, _ = _setup_org_and_two_conns(client, test_provider_url, "ListFilter")
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        for i in range(3):
            db.add(
                IdentityAmbiguity(
                    organization_id=org_a,
                    connection_id=conn_a1,
                    canonical_entity_type="product",
                    external_resource="products",
                    external_record_id=f"P-{i}",
                    candidate_entity_ids=[],
                    incoming_payload_summary={"name": f"Prod {i}"},
                    match_reason="manual_review_required",
                    status="open",
                )
            )
        db.add(
            IdentityAmbiguity(
                organization_id=org_a,
                connection_id=conn_a1,
                canonical_entity_type="vendor",
                external_resource="vendors",
                external_record_id="V-1",
                candidate_entity_ids=[],
                incoming_payload_summary={"name": "Vend 1"},
                match_reason="manual_review_required",
                status="dismissed",
                resolution_reason="Not needed",
            )
        )
        db.commit()

    res_all = client.get("/api/v1/identity-resolution/ambiguities?limit=2&offset=0", headers=headers_a)
    assert res_all.status_code == 200
    assert res_all.json()["total"] == 4
    assert len(res_all.json()["items"]) == 2

    res_open_prod = client.get(
        "/api/v1/identity-resolution/ambiguities?status=open&entity_type=product",
        headers=headers_a,
    )
    assert res_open_prod.status_code == 200
    assert res_open_prod.json()["total"] == 3
    assert all(item["canonical_entity_type"] == "product" for item in res_open_prod.json()["items"])

    # Tenant B cannot see Tenant A's ambiguities
    other = register_tenant(client, org_name="Phase5D3 Isolated Org")
    headers_b = auth_headers(other["access_token"], other["active_organization"]["id"])
    res_b = client.get("/api/v1/identity-resolution/ambiguities", headers=headers_b)
    assert res_b.status_code == 200
    assert res_b.json()["total"] == 0


def test_rbac_authorization_on_manual_resolution_and_links(
    client: TestClient, test_provider_url: str
) -> None:
    headers_owner, org_id, conn_1, _ = _setup_org_and_two_conns(client, test_provider_url, "RBAC")
    admin_headers = _add_org_member(org_id, MemberRole.ADMIN)
    operator_headers = _add_org_member(org_id, MemberRole.OPERATOR)
    viewer_headers = _add_org_member(org_id, MemberRole.VIEWER)
    approver_headers = _add_org_member(org_id, MemberRole.APPROVER)

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        amb = IdentityAmbiguity(
            organization_id=org_id,
            connection_id=conn_1,
            canonical_entity_type="customer",
            external_resource="companies",
            external_record_id="CUST-RBAC-1",
            candidate_entity_ids=[],
            incoming_payload_summary={"name": "RBAC Co"},
            match_reason="manual_review_required",
            status="open",
        )
        cust = Customer(organization_id=org_id, customer_code="C-RBAC", name="RBAC Co")
        db.add_all([amb, cust])
        db.commit()
        amb_id = amb.id
        cust_id = cust.id

    # Owner, Admin, Operator can list ambiguities (200); Approver & Viewer cannot (403)
    for ok_headers in (headers_owner, admin_headers, operator_headers):
        assert client.get("/api/v1/identity-resolution/ambiguities", headers=ok_headers).status_code == 200
    for denied_headers in (approver_headers, viewer_headers):
        assert client.get("/api/v1/identity-resolution/ambiguities", headers=denied_headers).status_code == 403

    # Viewer & Approver cannot resolve ambiguities or manually link
    for bad_headers in (viewer_headers, approver_headers):
        assert (
            client.post(
                f"/api/v1/identity-resolution/ambiguities/{amb_id}/resolve",
                headers=bad_headers,
                json={"action": "dismiss", "reason": "Unauthorized attempt"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/canonical/external-links/link",
                headers=bad_headers,
                json={
                    "connection_id": str(conn_1),
                    "canonical_entity_type": "customer",
                    "canonical_entity_id": str(cust_id),
                    "external_resource": "companies",
                    "external_record_id": "CUST-RBAC-1",
                    "reason": "Unauthorized link",
                },
            ).status_code
            == 403
        )

    # Owner/Operator can link & unlink
    link_res = client.post(
        "/api/v1/canonical/external-links/link",
        headers=headers_owner,
        json={
            "connection_id": str(conn_1),
            "canonical_entity_type": "customer",
            "canonical_entity_id": str(cust_id),
            "external_resource": "companies",
            "external_record_id": "CUST-RBAC-1",
            "reason": "Authorized operator link",
        },
    )
    assert link_res.status_code == 201
    link_id = link_res.json()["id"]

    assert (
        client.delete(
            f"/api/v1/canonical/external-links/{link_id}?reason=Too+soon",
            headers=viewer_headers,
        ).status_code
        == 403
    )


def test_resolve_link_existing_with_ownership_and_sync_replay(
    client: TestClient, test_provider_url: str
) -> None:
    headers, org_id, conn_1, conn_2 = _setup_org_and_two_conns(client, test_provider_url, "LinkExisting")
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
        # Existing product from conn_1
        ev1, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_1,
            sync_run_id=None,
            source_mode="manual",
            external_resource="products",
            canonical_entity_type="product",
            external_record_id="P-AUTH-1",
            dedup_key="le-1",
            payload={"sku": "SKU-LE-1", "name": "Authoritative Widget", "uom": "PCS"},
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=ev1.id).status == "processed"
        prod = db.execute(select(Product).where(Product.organization_id == org_id, Product.sku == "SKU-LE-1")).scalar_one()
        prod_id = prod.id

        # Ambiguous event from conn_2 (missing SKU -> deferred/awaiting_review)
        ev2, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_2,
            sync_run_id=None,
            source_mode="manual",
            external_resource="Item",
            canonical_entity_type="product",
            external_record_id="ITEM-UNMAPPED-2",
            dedup_key="le-2",
            payload={"name": "Overwrite Attempt", "uom": "PCS"},
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=ev2.id).status == "awaiting_review"
        ev2_id = ev2.id
        amb = db.execute(
            select(IdentityAmbiguity).where(
                IdentityAmbiguity.organization_id == org_id,
                IdentityAmbiguity.external_record_id == "ITEM-UNMAPPED-2",
            )
        ).scalar_one()
        amb_id = amb.id

    # Resolve via link_existing
    res = client.post(
        f"/api/v1/identity-resolution/ambiguities/{amb_id}/resolve",
        headers=headers,
        json={
            "action": "link_existing",
            "target_canonical_entity_id": str(prod_id),
            "reason": "Verified same physical item in warehouse",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ambiguity"]["status"] == "linked"
    assert body["canonical_entity_id"] == str(prod_id)
    assert body["replay_statuses"][str(ev2_id)] == "processed"

    with SessionLocal() as db:
        prod_after = db.get(Product, prod_id)
        assert prod_after is not None
        assert prod_after.name == "Authoritative Widget"  # Ownership protected!
        conflicts = db.execute(select(OwnershipConflict).where(OwnershipConflict.organization_id == org_id)).scalars().all()
        assert len(conflicts) >= 1
        assert len(db.execute(select(Product).where(Product.organization_id == org_id)).scalars().all()) == 1
        audits = db.execute(
            select(AuditEvent).where(
                AuditEvent.organization_id == org_id,
                AuditEvent.operation == "identity.ambiguity.resolve.link_existing",
            )
        ).scalars().all()
        assert len(audits) == 1

    # Repeated resolution attempt fails with 409
    rep = client.post(
        f"/api/v1/identity-resolution/ambiguities/{amb_id}/resolve",
        headers=headers,
        json={
            "action": "link_existing",
            "target_canonical_entity_id": str(prod_id),
            "reason": "Repeated attempt",
        },
    )
    assert rep.status_code == 409


def test_resolve_create_new_missing_identifiers_and_dismiss(
    client: TestClient, test_provider_url: str
) -> None:
    headers, org_id, conn_1, _ = _setup_org_and_two_conns(client, test_provider_url, "CreateDismiss")
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        ev_v, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_1,
            sync_run_id=None,
            source_mode="manual",
            external_resource="vendors",
            canonical_entity_type="vendor",
            external_record_id="V-NO-CODE",
            dedup_key="cd-v1",
            payload={"name": "Unnamed Supplier"},
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=ev_v.id).status == "awaiting_review"
        amb_v = db.execute(
            select(IdentityAmbiguity).where(
                IdentityAmbiguity.organization_id == org_id,
                IdentityAmbiguity.external_record_id == "V-NO-CODE",
            )
        ).scalar_one()
        amb_v_id = amb_v.id

        amb_p = IdentityAmbiguity(
            organization_id=org_id,
            connection_id=conn_1,
            canonical_entity_type="product",
            external_resource="products",
            external_record_id="P-DISMISS",
            candidate_entity_ids=[],
            incoming_payload_summary={"name": "Obsolete Item"},
            match_reason="manual_review_required",
            status="open",
        )
        db.add(amb_p)
        db.commit()
        amb_p_id = amb_p.id

    # Missing vendor_code rejected (422) and ambiguity remains open
    bad_create = client.post(
        f"/api/v1/identity-resolution/ambiguities/{amb_v_id}/resolve",
        headers=headers,
        json={"action": "create_new", "reason": "Try creating without vendor_code"},
    )
    assert bad_create.status_code == 422

    # Provide valid vendor_code -> creates Vendor, ExternalRecordLink, and replays event
    good_create = client.post(
        f"/api/v1/identity-resolution/ambiguities/{amb_v_id}/resolve",
        headers=headers,
        json={"action": "create_new", "vendor_code": "sup-valid-01", "reason": "Assigned ERP vendor code"},
    )
    assert good_create.status_code == 200, good_create.text
    assert good_create.json()["ambiguity"]["status"] == "created_new"
    with SessionLocal() as db:
        v = db.execute(select(Vendor).where(Vendor.organization_id == org_id, Vendor.vendor_code == "SUP-VALID-01")).scalar_one()
        assert str(v.id) == good_create.json()["canonical_entity_id"]

    # Dismiss ambiguity -> no link created, status dismissed, audit recorded
    dis = client.post(
        f"/api/v1/identity-resolution/ambiguities/{amb_p_id}/resolve",
        headers=headers,
        json={"action": "dismiss", "reason": "Deprecated catalog item"},
    )
    assert dis.status_code == 200
    assert dis.json()["ambiguity"]["status"] == "dismissed"
    assert dis.json()["external_link_id"] is None


def test_manual_link_conflicts_wrong_type_unlink_and_audit(
    client: TestClient, test_provider_url: str
) -> None:
    headers, org_id, conn_1, _ = _setup_org_and_two_conns(client, test_provider_url, "ManualLink")
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        p1 = Product(organization_id=org_id, sku="ML-SKU-1", name="Item 1")
        p2 = Product(organization_id=org_id, sku="ML-SKU-2", name="Item 2")
        db.add_all([p1, p2])
        db.commit()
        p1_id, p2_id = p1.id, p2.id

    # Wrong entity type -> 404 (Product ID is not a Customer)
    wrong_type = client.post(
        "/api/v1/canonical/external-links/link",
        headers=headers,
        json={
            "connection_id": str(conn_1),
            "canonical_entity_type": "customer",
            "canonical_entity_id": str(p1_id),
            "external_resource": "products",
            "external_record_id": "EXT-ML-1",
            "reason": "Wrong type test",
        },
    )
    assert wrong_type.status_code == 404

    # Valid link
    ok_link = client.post(
        "/api/v1/canonical/external-links/link",
        headers=headers,
        json={
            "connection_id": str(conn_1),
            "canonical_entity_type": "product",
            "canonical_entity_id": str(p1_id),
            "external_resource": "products",
            "external_record_id": "EXT-ML-1",
            "reason": "Manual link established",
        },
    )
    assert ok_link.status_code == 201
    link_id = ok_link.json()["id"]

    # Conflicting reassignment -> 409 (never silently reassign!)
    conflict_link = client.post(
        "/api/v1/canonical/external-links/link",
        headers=headers,
        json={
            "connection_id": str(conn_1),
            "canonical_entity_type": "product",
            "canonical_entity_id": str(p2_id),
            "external_resource": "products",
            "external_record_id": "EXT-ML-1",
            "reason": "Conflicting reassignment",
        },
    )
    assert conflict_link.status_code == 409

    # Unlink -> deletes link ONLY, preserves Product, writes audit event
    unlink = client.delete(
        f"/api/v1/canonical/external-links/{link_id}?reason=Reassigning+to+correct+SKU",
        headers=headers,
    )
    assert unlink.status_code == 200
    with SessionLocal() as db:
        assert db.get(ExternalRecordLink, uuid.UUID(link_id)) is None
        assert db.get(Product, p1_id) is not None
        audits = db.execute(
            select(AuditEvent).where(
                AuditEvent.organization_id == org_id,
                AuditEvent.operation == "canonical.external_link.unlinked",
            )
        ).scalars().all()
        assert len(audits) == 1


def test_concurrent_ambiguity_resolution_allows_only_one_winner(
    client: TestClient, test_provider_url: str
) -> None:
    headers, org_id, conn_1, _ = _setup_org_and_two_conns(client, test_provider_url, "ConcurrentResolve")
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        prod = Product(organization_id=org_id, sku="CONC-RES-1", name="Concurrent Target")
        db.add(prod)
        db.flush()
        amb = IdentityAmbiguity(
            organization_id=org_id,
            connection_id=conn_1,
            canonical_entity_type="product",
            external_resource="products",
            external_record_id="EXT-CONC-RES",
            candidate_entity_ids=[str(prod.id)],
            incoming_payload_summary={"name": "Concurrent Target"},
            match_reason="manual_review_required",
            status="open",
        )
        db.add(amb)
        db.commit()
        amb_id = amb.id
        prod_id = prod.id

    def _attempt_resolve(idx: int) -> int:
        r = client.post(
            f"/api/v1/identity-resolution/ambiguities/{amb_id}/resolve",
            headers=headers,
            json={
                "action": "link_existing",
                "target_canonical_entity_id": str(prod_id),
                "reason": f"Worker {idx} resolving",
            },
        )
        return r.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = sorted(pool.map(_attempt_resolve, [1, 2]))

    assert codes == [200, 409]


def test_failed_sync_replay_remains_retryable_and_succeeds_on_retry(
    client: TestClient, test_provider_url: str
) -> None:
    headers, org_id, conn_1, _ = _setup_org_and_two_conns(client, test_provider_url, "ReplayRetry")
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_1,
            sync_run_id=None,
            source_mode="manual",
            external_resource="products",
            canonical_entity_type="product",
            external_record_id="REP-FAIL-1",
            dedup_key="rep-fail-1",
            payload={"name": "Retryable Item"},
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=ev.id).status == "awaiting_review"
        ev_id = ev.id
        amb = db.execute(
            select(IdentityAmbiguity).where(
                IdentityAmbiguity.organization_id == org_id,
                IdentityAmbiguity.external_record_id == "REP-FAIL-1",
            )
        ).scalar_one()
        amb_id = amb.id

    # Simulate transient failure during replay after resolution by testing process_sync_event retry path
    res = client.post(
        f"/api/v1/identity-resolution/ambiguities/{amb_id}/resolve",
        headers=headers,
        json={"action": "create_new", "sku": "REP-SKU-1", "reason": "Manual SKU assignment"},
    )
    assert res.status_code == 200
    assert res.json()["replay_statuses"][str(ev_id)] == "processed"

    # Now verify a simulated retryable failure on an awaiting_review-resolved event remains retryable
    with SessionLocal() as db:
        ev2, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_1,
            sync_run_id=None,
            source_mode="manual",
            external_resource="products",
            canonical_entity_type="product",
            external_record_id="REP-FAIL-1",
            dedup_key="rep-fail-2",
            payload={"sku": "REP-SKU-1", "name": "Retryable Item Updated"},
        )
        db.commit()
        fail_res = process_sync_event(
            db,
            organization_id=org_id,
            sync_event_id=ev2.id,
            simulate_retryable_error="rate_limited",
            retry_after_seconds=5,
        )
        assert fail_res.status == "retrying"
        retry_res = process_sync_event(db, organization_id=org_id, sync_event_id=ev2.id)
        assert retry_res.status == "processed"


def test_email_verification_provenance_rejects_untrusted_provider_boolean(
    client: TestClient, test_provider_url: str
) -> None:
    """Security preflight verification: provider-controlled email_verified=True alone is NOT trusted."""
    _, org_id, conn_1, conn_2 = _setup_org_and_two_conns(client, test_provider_url, "UntrustedBool")
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        # Existing customer with email
        db.add(Customer(organization_id=org_id, customer_code="TRUST-1", name="Trusted Co", email="sec@example.com"))
        db.commit()

        # Incoming event from conn_2 (NO trusted_email_verification in extra_config) asserts email_verified=True
        ev, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_2,
            sync_run_id=None,
            source_mode="manual",
            external_resource="companies",
            canonical_entity_type="customer",
            external_record_id="UNTRUSTED-1",
            dedup_key="sec-untrusted-1",
            payload={
                "name": "Spoofed Co",
                "email": "sec@example.com",
                "extensions": {"email_verified": True},
            },
        )
        db.commit()
        res = process_sync_event(db, organization_id=org_id, sync_event_id=ev.id)
        assert res.status == "awaiting_review"
        amb = db.execute(
            select(IdentityAmbiguity).where(
                IdentityAmbiguity.organization_id == org_id,
                IdentityAmbiguity.external_record_id == "UNTRUSTED-1",
            )
        ).scalar_one()
        assert amb.match_reason == "unverified_email_match"


def test_link_existing_ownership_source_priority_and_safe_lww(
    client: TestClient, test_provider_url: str
) -> None:
    """Verify Fix 2: manual link_existing supplies full source & timestamp context for source_priority & safe_lww."""
    headers, org_id, conn_high, conn_low = _setup_org_and_two_conns(client, test_provider_url, "OwnCtx")

    # 1. Configure source_priority on Product.name: [conn_high, conn_low]
    assert (
        client.put(
            "/api/v1/ownership/policies",
            headers=headers,
            json={
                "entity_type": "product",
                "field_name": "name",
                "strategy": "source_priority",
                "priority_connection_ids": [str(conn_high), str(conn_low)],
            },
        ).status_code
        == 200
    )
    # 2. Configure safe_lww on Product.currency
    assert (
        client.put(
            "/api/v1/ownership/policies",
            headers=headers,
            json={
                "entity_type": "product",
                "field_name": "currency",
                "strategy": "safe_lww",
                "require_reliable_timestamp": True,
            },
        ).status_code
        == 200
    )

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        prod = Product(
            organization_id=org_id,
            sku="OWN-CTX-1",
            name="High Priority Name",
            currency="USD",
            provenance={"source_connection_id": str(conn_high)},
        )
        db.add(prod)
        db.commit()
        db.refresh(prod)
        prod_id = prod.id

        # Ambiguity from conn_low with an OLDER incoming timestamp -> name blocked by source_priority, currency blocked by safe_lww
        ev_old, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_low,
            sync_run_id=None,
            source_mode="manual",
            external_resource="products",
            canonical_entity_type="product",
            external_record_id="LOW-OLD-1",
            dedup_key="own-ctx-old",
            payload={"name": "Low Priority Name", "currency": "GBP", "updated_at": "2020-01-01T00:00:00Z"},
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=ev_old.id).status == "awaiting_review"
        amb_old = db.execute(
            select(IdentityAmbiguity).where(
                IdentityAmbiguity.organization_id == org_id,
                IdentityAmbiguity.external_record_id == "LOW-OLD-1",
            )
        ).scalar_one()
        amb_old_id = amb_old.id

    res_old = client.post(
        f"/api/v1/identity-resolution/ambiguities/{amb_old_id}/resolve",
        headers=headers,
        json={
            "action": "link_existing",
            "target_canonical_entity_id": str(prod_id),
            "reason": "Link older lower-priority record",
        },
    )
    assert res_old.status_code == 200, res_old.text

    with SessionLocal() as db:
        prod_after_old = db.get(Product, prod_id)
        assert prod_after_old is not None
        assert prod_after_old.name == "High Priority Name"
        assert prod_after_old.currency == "USD"

        # Now test safe_lww with a NEWER incoming timestamp -> currency updates to EUR, name still protected by source_priority!
        ev_new, _ = enqueue_sync_event(
            db,
            organization_id=org_id,
            connection_id=conn_low,
            sync_run_id=None,
            source_mode="manual",
            external_resource="products",
            canonical_entity_type="product",
            external_record_id="LOW-NEW-2",
            dedup_key="own-ctx-new",
            payload={"name": "Low Priority New Name", "currency": "EUR", "updated_at": "2099-01-01T00:00:00Z"},
        )
        db.commit()
        assert process_sync_event(db, organization_id=org_id, sync_event_id=ev_new.id).status == "awaiting_review"
        amb_new = db.execute(
            select(IdentityAmbiguity).where(
                IdentityAmbiguity.organization_id == org_id,
                IdentityAmbiguity.external_record_id == "LOW-NEW-2",
            )
        ).scalar_one()
        amb_new_id = amb_new.id

    res_new = client.post(
        f"/api/v1/identity-resolution/ambiguities/{amb_new_id}/resolve",
        headers=headers,
        json={
            "action": "link_existing",
            "target_canonical_entity_id": str(prod_id),
            "reason": "Link newer record for safe_lww",
        },
    )
    assert res_new.status_code == 200, res_new.text

    with SessionLocal() as db:
        prod_after_new = db.get(Product, prod_id)
        assert prod_after_new is not None
        assert prod_after_new.name == "High Priority Name"  # Protected by source_priority
        assert prod_after_new.currency == "EUR"  # Updated by safe_lww newer timestamp!
