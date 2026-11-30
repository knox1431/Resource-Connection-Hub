from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from unittest.mock import patch
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.database import get_session_factory
from app.core.security import MemberRole, TenantContext
from app.modules.audit.models import AuditEvent
from app.modules.canonical_model.models import Customer, InventoryBalance, InventoryLocation, Product
from app.modules.ownership.models import OwnershipConflict
from app.modules.ownership.schemas import ResolveConflictRequest
from app.modules.ownership.service import resolve_conflict
from tests.conftest import auth_headers, register_tenant
from tests.test_module3_auth_manager import _create_conn_and_active_def


def _seed_customer_conflict(
    db: Session,
    *,
    org_id: uuid.UUID,
    conn_id: uuid.UUID,
    field_name: str = "email",
    existing_val: str = "old@example.com",
    incoming_val: str = "new@example.com",
) -> tuple[Customer, OwnershipConflict]:
    cust = Customer(
        organization_id=org_id,
        customer_code=f"CUST-{uuid.uuid4().hex[:6]}",
        name=existing_val if field_name == "name" else "Acme Corp",
        email=existing_val if field_name == "email" else "acme@example.com",
        currency="USD",
        status="active",
        provenance={"source_mode": "initial"},
    )
    db.add(cust)
    db.flush()

    conflict = OwnershipConflict(
        organization_id=org_id,
        entity_type="customer",
        entity_id=str(cust.id),
        field_name=field_name,
        existing_value=existing_val,
        incoming_value=incoming_val,
        incoming_source_connection_id=conn_id,
        policy_strategy="manual_review",
        reason="Test conflict",
        status="open",
    )
    db.add(conflict)
    db.commit()
    db.refresh(cust)
    db.refresh(conflict)
    return cust, conflict


def test_1_2_and_8_9_accept_incoming_updates_canonical_provenance_and_idempotency(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P4C Accept Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    conn_id = uuid.UUID(conn_id_str)

    db = get_session_factory()()
    try:
        prod = Product(
            organization_id=org_id,
            sku=f"SKU-{uuid.uuid4().hex[:6]}",
            name="Widget",
        )
        loc = InventoryLocation(
            organization_id=org_id,
            code=f"WH-{uuid.uuid4().hex[:4]}",
            name="Main Warehouse",
        )
        db.add_all([prod, loc])
        db.flush()
        bal = InventoryBalance(
            organization_id=org_id,
            product_id=prod.id,
            location_id=loc.id,
            on_hand_qty=Decimal("10.0000"),
            reserved_qty=Decimal("0"),
            available_qty=Decimal("10.0000"),
            provenance={"source_mode": "initial"},
        )
        db.add(bal)
        db.flush()

        conflict = OwnershipConflict(
            organization_id=org_id,
            entity_type="inventory_balance",
            entity_id=str(bal.id),
            field_name="on_hand_qty",
            existing_value=10,
            incoming_value="25.5",
            incoming_source_connection_id=conn_id,
            policy_strategy="manual_review",
            reason="Protected inventory mismatch",
            status="open",
        )
        db.add(conflict)
        db.commit()
        bal_id = bal.id
        conflict_id = conflict.id
    finally:
        db.close()

    # 1 & 2: accept_incoming updates InventoryBalance.on_hand_qty, provenance, and as_of_timestamp
    r1 = client.post(
        f"/api/v1/ownership/conflicts/{conflict_id}/resolve",
        headers=headers,
        json={"resolution_action": "accept_incoming"},
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["status"] == "resolved"

    db = get_session_factory()()
    try:
        bal_after = db.execute(select(InventoryBalance).where(InventoryBalance.id == bal_id)).scalar_one()
        assert bal_after.on_hand_qty == Decimal("25.5000")
        assert bal_after.provenance["last_conflict_id"] == str(conflict_id)
        assert bal_after.provenance["resolution_action"] == "accept_incoming"
        assert bal_after.provenance["source_connection_id"] == str(conn_id)
        assert bal_after.as_of_timestamp is not None
    finally:
        db.close()

    # 8: Identical repeated resolution is idempotent (returns 200 without duplicate audit)
    r2 = client.post(
        f"/api/v1/ownership/conflicts/{conflict_id}/resolve",
        headers=headers,
        json={"resolution_action": "accept_incoming"},
    )
    assert r2.status_code == 200
    assert r2.json()["status"] == "resolved"

    db = get_session_factory()()
    try:
        audits = (
            db.execute(
                select(AuditEvent).where(
                    AuditEvent.organization_id == org_id,
                    AuditEvent.operation == "ownership.conflict.resolved",
                )
            )
            .scalars()
            .all()
        )
        assert len(audits) == 1
    finally:
        db.close()

    # 9: Conflicting repeated resolution returns 409
    r_conf = client.post(
        f"/api/v1/ownership/conflicts/{conflict_id}/resolve",
        headers=headers,
        json={"resolution_action": "keep_existing"},
    )
    assert r_conf.status_code == 409
    assert r_conf.json()["error"]["code"] == "conflict_already_resolved"


def test_3_4_5_6_custom_value_validation_and_keep_existing(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P4C Custom Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    conn_id = uuid.UUID(conn_id_str)

    db = get_session_factory()()
    try:
        cust1, c1 = _seed_customer_conflict(db, org_id=org_id, conn_id=conn_id, field_name="email")
        cust2, c2 = _seed_customer_conflict(
            db,
            org_id=org_id,
            conn_id=conn_id,
            field_name="name",
            existing_val="Keep Me Corp",
            incoming_val="Overwrite Corp",
        )
        cust1_id, c1_id = cust1.id, c1.id
        cust2_id, c2_id = cust2.id, c2.id
    finally:
        db.close()

    # 5: Missing custom_value rejected (422)
    r_missing = client.post(
        f"/api/v1/ownership/conflicts/{c1_id}/resolve",
        headers=headers,
        json={"resolution_action": "custom_value"},
    )
    assert r_missing.status_code == 422
    assert r_missing.json()["error"]["code"] == "custom_value_required"

    # 4: Invalid custom_value rejected (invalid email)
    r_bad = client.post(
        f"/api/v1/ownership/conflicts/{c1_id}/resolve",
        headers=headers,
        json={"resolution_action": "custom_value", "custom_value": "not-an-email"},
    )
    assert r_bad.status_code == 422
    assert r_bad.json()["error"]["code"] == "invalid_resolved_value"

    # 3: Valid custom_value updates canonical entity + provenance
    r_ok = client.post(
        f"/api/v1/ownership/conflicts/{c1_id}/resolve",
        headers=headers,
        json={"resolution_action": "custom_value", "custom_value": "approved@acme.example"},
    )
    assert r_ok.status_code == 200, r_ok.text

    # 6: keep_existing preserves canonical entity's existing value
    r_keep = client.post(
        f"/api/v1/ownership/conflicts/{c2_id}/resolve",
        headers=headers,
        json={"resolution_action": "keep_existing"},
    )
    assert r_keep.status_code == 200

    db = get_session_factory()()
    try:
        c1_ent = db.execute(select(Customer).where(Customer.id == cust1_id)).scalar_one()
        assert c1_ent.email == "approved@acme.example"
        assert c1_ent.provenance["source_mode"] == "manual_conflict_resolution"

        c2_ent = db.execute(select(Customer).where(Customer.id == cust2_id)).scalar_one()
        assert c2_ent.name == "Keep Me Corp"
    finally:
        db.close()


def test_7_atomic_rollback_on_failure(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P4C Rollback Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    conn_id = uuid.UUID(conn_id_str)

    db = get_session_factory()()
    try:
        cust, conflict = _seed_customer_conflict(
            db,
            org_id=org_id,
            conn_id=conn_id,
            field_name="name",
            existing_val="Original Name",
            incoming_val="Updated Name",
        )
        cust_id, conflict_id = cust.id, conflict.id
    finally:
        db.close()

    with patch(
        "app.modules.ownership.service.record_audit_event",
        side_effect=RuntimeError("Simulated audit DB failure"),
    ):
        try:
            client.post(
                f"/api/v1/ownership/conflicts/{conflict_id}/resolve",
                headers=headers,
                json={"resolution_action": "accept_incoming"},
            )
        except RuntimeError:
            pass

    db = get_session_factory()()
    try:
        cust_after = db.execute(select(Customer).where(Customer.id == cust_id)).scalar_one()
        conf_after = db.execute(select(OwnershipConflict).where(OwnershipConflict.id == conflict_id)).scalar_one()
        assert cust_after.name == "Original Name"
        assert conf_after.status == "open"
    finally:
        db.close()


def test_10_concurrent_identical_resolution_real_postgres(
    client: TestClient, test_provider_url: str, test_db_url: str
) -> None:
    headers, conn_id_str = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P4C Conc Conn"
    )
    org_id = uuid.UUID(headers["X-Organization-ID"])
    conn_id = uuid.UUID(conn_id_str)

    engine = create_engine(test_db_url, pool_pre_ping=True)
    with Session(engine) as s:
        cust, conflict = _seed_customer_conflict(
            s,
            org_id=org_id,
            conn_id=conn_id,
            field_name="name",
            existing_val="Before Conc",
            incoming_val="After Conc",
        )
        cust_id, conflict_id = cust.id, conflict.id

    ctx = TenantContext(
        user_id=uuid.uuid4(),
        email="approver@example.com",
        organization_id=org_id,
        role=MemberRole.APPROVER,
        correlation_id="corr-p4c-conc",
    )

    def _resolve_once() -> str:
        with Session(engine) as s:
            res = resolve_conflict(
                s, ctx, conflict_id, ResolveConflictRequest(resolution_action="accept_incoming")
            )
            return res.status

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(lambda _: _resolve_once(), range(4)))
    assert statuses == ["resolved", "resolved", "resolved", "resolved"]

    with Session(engine) as s:
        cust_after = s.execute(select(Customer).where(Customer.id == cust_id)).scalar_one()
        assert cust_after.name == "After Conc"
        audits = (
            s.execute(
                select(AuditEvent).where(
                    AuditEvent.organization_id == org_id,
                    AuditEvent.operation == "ownership.conflict.resolved",
                )
            )
            .scalars()
            .all()
        )
        assert len(audits) == 1
    engine.dispose()


def test_11_12_13_14_tenant_isolation_unsupported_and_policy_connection_checks(
    client: TestClient, test_provider_url: str
) -> None:
    headers_a, conn_a = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P4C OrgA"
    )
    headers_b, conn_b = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P4C OrgB"
    )
    org_a = uuid.UUID(headers_a["X-Organization-ID"])
    org_b = uuid.UUID(headers_b["X-Organization-ID"])

    db = get_session_factory()()
    try:
        cust_a, conf_a = _seed_customer_conflict(
            db, org_id=org_a, conn_id=uuid.UUID(conn_a), field_name="name"
        )
        # 12: Cross-tenant canonical entity reference inside Org B conflict
        cross_conf = OwnershipConflict(
            organization_id=org_b,
            entity_type="customer",
            entity_id=str(cust_a.id),
            field_name="name",
            existing_value="X",
            incoming_value="Y",
            policy_strategy="manual_review",
            reason="Cross-tenant entity",
            status="open",
        )
        # 13: Unsupported entity_type and immutable field
        bad_ent = OwnershipConflict(
            organization_id=org_a,
            entity_type="unknown_entity",
            entity_id=str(uuid.uuid4()),
            field_name="name",
            existing_value="X",
            incoming_value="Y",
            policy_strategy="manual_review",
            reason="Bad entity",
            status="open",
        )
        bad_field = OwnershipConflict(
            organization_id=org_a,
            entity_type="customer",
            entity_id=str(cust_a.id),
            field_name="organization_id",
            existing_value=str(org_a),
            incoming_value=str(org_b),
            policy_strategy="manual_review",
            reason="Immutable field",
            status="open",
        )
        db.add_all([cross_conf, bad_ent, bad_field])
        db.commit()
        conf_a_id = conf_a.id
        cross_conf_id = cross_conf.id
        bad_ent_id = bad_ent.id
        bad_field_id = bad_field.id
    finally:
        db.close()

    # 11: Cross-tenant conflict resolution returns 404
    assert (
        client.post(
            f"/api/v1/ownership/conflicts/{conf_a_id}/resolve",
            headers=headers_b,
            json={"resolution_action": "accept_incoming"},
        ).status_code
        == 404
    )

    # 12: Cross-tenant canonical entity returns 404
    assert (
        client.post(
            f"/api/v1/ownership/conflicts/{cross_conf_id}/resolve",
            headers=headers_b,
            json={"resolution_action": "accept_incoming"},
        ).status_code
        == 404
    )

    # 13: Unsupported entity and immutable field fail safely (422)
    r_bad_ent = client.post(
        f"/api/v1/ownership/conflicts/{bad_ent_id}/resolve",
        headers=headers_a,
        json={"resolution_action": "accept_incoming"},
    )
    assert r_bad_ent.status_code == 422
    assert r_bad_ent.json()["error"]["code"] == "unsupported_conflict_entity_type"

    r_bad_field = client.post(
        f"/api/v1/ownership/conflicts/{bad_field_id}/resolve",
        headers=headers_a,
        json={"resolution_action": "accept_incoming"},
    )
    assert r_bad_field.status_code == 422
    assert r_bad_field.json()["error"]["code"] == "unsupported_conflict_field"

    # 14: Cross-tenant connection references in upsert_policy rejected (404)
    r_pol1 = client.put(
        "/api/v1/ownership/policies",
        headers=headers_b,
        json={
            "entity_type": "customer",
            "field_name": "name",
            "strategy": "authoritative_source",
            "authoritative_connection_id": conn_a,
        },
    )
    assert r_pol1.status_code == 404

    r_pol2 = client.put(
        "/api/v1/ownership/policies",
        headers=headers_b,
        json={
            "entity_type": "customer",
            "field_name": "email",
            "strategy": "source_priority",
            "priority_connection_ids": [conn_b, conn_a],
        },
    )
    assert r_pol2.status_code == 404
