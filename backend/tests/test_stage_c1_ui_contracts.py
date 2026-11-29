"""Stage C.1 Frontend-Backend API Contract & RBAC Verification Tests."""
from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.core.database import get_session_factory
from app.core.security import MemberRole, create_access_token
from app.modules.canonical_model.models import IdentityAmbiguity
from app.modules.identity.models import Membership, User
from tests.conftest import auth_headers
from tests.test_module3_auth_manager import _create_conn_and_active_def


def _member_headers(org_id: uuid.UUID, role: MemberRole) -> dict[str, str]:
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        email = f"c1-{role.value}-{uuid.uuid4().hex[:8]}@example.com"
        u = User(email=email, password_hash="not-used", full_name=f"C1 {role.value}")
        db.add(u)
        db.flush()
        db.add(Membership(user_id=u.id, organization_id=org_id, role=role.value))
        db.commit()
        tok = create_access_token(user_id=u.id, email=email, default_organization_id=org_id)
        return auth_headers(tok, str(org_id))


def test_stage_c1_identity_review_and_catalog_contracts_and_rbac(
    client: TestClient, test_provider_url: str
) -> None:
    headers_owner, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="StageC1-Conn"
    )
    me = client.get("/api/v1/auth/me", headers=headers_owner).json()
    org_id = uuid.UUID(me["active_organization"]["id"])

    viewer_h = _member_headers(org_id, MemberRole.VIEWER)
    approver_h = _member_headers(org_id, MemberRole.APPROVER)
    operator_h = _member_headers(org_id, MemberRole.OPERATOR)

    # 1. Catalog endpoints supported by /catalog
    for slug in (
        "customers",
        "contacts",
        "products",
        "inventory-locations",
        "inventory-balances",
        "vendors",
        "purchase-order-references",
        "purchase-order-lines",
        "goods-receipts",
        "goods-receipt-lines",
    ):
        assert client.get(f"/api/v1/canonical/{slug}", headers=viewer_h).status_code == 200

    # 2. Writable catalog endpoints require OPERATOR_ROLES
    prod_payload = {"sku": "C1-SKU-1", "name": "Stage C1 Widget", "unit_cost": 10}
    assert client.post("/api/v1/canonical/products", headers=viewer_h, json=prod_payload).status_code == 403
    assert client.post("/api/v1/canonical/products", headers=approver_h, json=prod_payload).status_code == 403
    prod_res = client.post("/api/v1/canonical/products", headers=operator_h, json=prod_payload)
    assert prod_res.status_code == 201
    prod_id = prod_res.json()["id"]

    # 3. Identity review endpoints require OPERATOR_ROLES
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        amb = IdentityAmbiguity(
            organization_id=org_id,
            connection_id=uuid.UUID(conn_id),
            canonical_entity_type="product",
            external_resource="products",
            external_record_id="EXT-C1-1",
            candidate_entity_ids=[prod_id],
            incoming_payload_summary={"name": "Stage C1 Widget"},
            match_reason="manual_review_required",
            status="open",
        )
        db.add(amb)
        db.commit()
        amb_id = amb.id

    assert client.get("/api/v1/identity-resolution/ambiguities", headers=viewer_h).status_code == 403
    assert client.get("/api/v1/identity-resolution/ambiguities", headers=approver_h).status_code == 403
    assert client.get("/api/v1/identity-resolution/ambiguities", headers=operator_h).status_code == 200

    # Operator resolves via link_existing
    res = client.post(
        f"/api/v1/identity-resolution/ambiguities/{amb_id}/resolve",
        headers=operator_h,
        json={
            "action": "link_existing",
            "target_canonical_entity_id": prod_id,
            "reason": "Verified in Stage C.1 contract test",
        },
    )
    assert res.status_code == 200
    assert res.json()["ambiguity"]["status"] == "linked"
