"""Phase 5D.1 IdentityAmbiguity model & migration persistence tests."""
from __future__ import annotations

import uuid
import pathlib
from datetime import datetime, timezone

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.modules.canonical_model.models import (
    IDENTITY_AMBIGUITY_ENTITY_TYPES,
    IDENTITY_AMBIGUITY_REASONS,
    IDENTITY_AMBIGUITY_STATUSES,
    IdentityAmbiguity,
)
from tests.conftest import auth_headers, register_tenant
from tests.test_module3_auth_manager import _create_conn_and_active_def


def _create_org_and_conn(client: TestClient, test_provider_url: str, name: str) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name=name
    )
    me = client.get("/api/v1/auth/me", headers=headers).json()
    org_id = uuid.UUID(me["active_organization"]["id"])
    user_id = uuid.UUID(me["user"]["id"])
    return org_id, uuid.UUID(conn_id), user_id


def test_identity_ambiguity_creation_and_candidate_persistence(
    client: TestClient, test_provider_url: str
) -> None:
    org_id, conn_id, _ = _create_org_and_conn(client, test_provider_url, "Phase5D1 Create Conn")
    cand_1 = str(uuid.uuid4())
    cand_2 = str(uuid.uuid4())

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        row = IdentityAmbiguity(
            organization_id=org_id,
            connection_id=conn_id,
            canonical_entity_type="customer",
            external_resource="companies",
            external_record_id="HS-COMP-101",
            candidate_entity_ids=[cand_1, cand_2],
            incoming_payload_summary={"name": "Acme Corp", "email": "ops@acme.example"},
            match_reason=IDENTITY_AMBIGUITY_REASONS[1],
            status="open",
        )
        db.add(row)
        db.commit()
        db.refresh(row)

        assert row.id is not None
        assert row.organization_id == org_id
        assert row.connection_id == conn_id
        assert row.canonical_entity_type == "customer"
        assert row.external_resource == "companies"
        assert row.external_record_id == "HS-COMP-101"
        assert row.candidate_entity_ids == [cand_1, cand_2]
        assert row.incoming_payload_summary == {"name": "Acme Corp", "email": "ops@acme.example"}
        assert row.status == "open"
        assert row.resolved_canonical_entity_id is None
        assert row.resolved_by_user_id is None
        assert row.resolved_at is None
        assert row.created_at is not None
        assert row.updated_at is not None


def test_identity_ambiguity_tenant_and_connection_ownership_isolation(
    client: TestClient, test_provider_url: str
) -> None:
    org_a, conn_a, _ = _create_org_and_conn(client, test_provider_url, "Phase5D1 OrgA Conn")
    org_b, conn_b, _ = _create_org_and_conn(client, test_provider_url, "Phase5D1 OrgB Conn")

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        amb_a = IdentityAmbiguity(
            organization_id=org_a,
            connection_id=conn_a,
            canonical_entity_type="contact",
            external_resource="contacts",
            external_record_id="EXT-1",
            candidate_entity_ids=[str(uuid.uuid4())],
            incoming_payload_summary={"email": "a@example.com"},
            match_reason="unverified_email_match",
            status="open",
        )
        amb_b = IdentityAmbiguity(
            organization_id=org_b,
            connection_id=conn_b,
            canonical_entity_type="contact",
            external_resource="contacts",
            external_record_id="EXT-1",
            candidate_entity_ids=[str(uuid.uuid4())],
            incoming_payload_summary={"email": "b@example.com"},
            match_reason="unverified_email_match",
            status="open",
        )
        db.add_all([amb_a, amb_b])
        db.commit()

        rows_a = db.execute(
            select(IdentityAmbiguity).where(IdentityAmbiguity.organization_id == org_a)
        ).scalars().all()
        rows_b = db.execute(
            select(IdentityAmbiguity).where(IdentityAmbiguity.organization_id == org_b)
        ).scalars().all()
        assert len(rows_a) == 1
        assert rows_a[0].connection_id == conn_a
        assert len(rows_b) == 1
        assert rows_b[0].connection_id == conn_b


def test_identity_ambiguity_open_deduplication_and_multiple_resolved_allowed(
    client: TestClient, test_provider_url: str
) -> None:
    org_id, conn_id, user_id = _create_org_and_conn(client, test_provider_url, "Phase5D1 Dedup Conn")

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        open_1 = IdentityAmbiguity(
            organization_id=org_id,
            connection_id=conn_id,
            canonical_entity_type="product",
            external_resource="products",
            external_record_id="PROD-DUP-1",
            candidate_entity_ids=[str(uuid.uuid4())],
            incoming_payload_summary={"sku": "DUP-1"},
            match_reason="ambiguous_sku_match",
            status="open",
        )
        db.add(open_1)
        db.commit()

        # Duplicate open ambiguity for same (org, conn, resource, external_record_id) must fail
        open_2 = IdentityAmbiguity(
            organization_id=org_id,
            connection_id=conn_id,
            canonical_entity_type="product",
            external_resource="products",
            external_record_id="PROD-DUP-1",
            candidate_entity_ids=[str(uuid.uuid4())],
            incoming_payload_summary={"sku": "DUP-1"},
            match_reason="ambiguous_sku_match",
            status="open",
        )
        db.add(open_2)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Multiple historical resolved rows for same external record must be allowed
        now = datetime.now(timezone.utc)
        for resolved_status in ("linked", "created_new", "dismissed"):
            hist = IdentityAmbiguity(
                organization_id=org_id,
                connection_id=conn_id,
                canonical_entity_type="product",
                external_resource="products",
                external_record_id="PROD-DUP-1",
                candidate_entity_ids=[str(uuid.uuid4())],
                incoming_payload_summary={"sku": "DUP-1"},
                match_reason="ambiguous_sku_match",
                status=resolved_status,
                resolved_canonical_entity_id=uuid.uuid4() if resolved_status != "dismissed" else None,
                resolved_by_user_id=user_id,
                resolved_at=now,
                resolution_reason=f"Resolved as {resolved_status}",
            )
            db.add(hist)
        db.commit()

        all_rows = db.execute(
            select(IdentityAmbiguity).where(
                IdentityAmbiguity.organization_id == org_id,
                IdentityAmbiguity.external_record_id == "PROD-DUP-1",
            )
        ).scalars().all()
        assert len(all_rows) == 4
        assert sorted(r.status for r in all_rows) == sorted(IDENTITY_AMBIGUITY_STATUSES)


def test_identity_ambiguity_status_and_entity_type_check_constraints(
    client: TestClient, test_provider_url: str
) -> None:
    org_id, conn_id, _ = _create_org_and_conn(client, test_provider_url, "Phase5D1 Check Conn")

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        bad_status = IdentityAmbiguity(
            organization_id=org_id,
            connection_id=conn_id,
            canonical_entity_type="vendor",
            external_resource="vendors",
            external_record_id="V-1",
            candidate_entity_ids=[],
            incoming_payload_summary={},
            match_reason="manual_review_required",
            status="invalid_status",
        )
        db.add(bad_status)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        bad_entity = IdentityAmbiguity(
            organization_id=org_id,
            connection_id=conn_id,
            canonical_entity_type="unsupported_entity",
            external_resource="vendors",
            external_record_id="V-2",
            candidate_entity_ids=[],
            incoming_payload_summary={},
            match_reason="manual_review_required",
            status="open",
        )
        db.add(bad_entity)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        assert "vendor" in IDENTITY_AMBIGUITY_ENTITY_TYPES


def test_identity_ambiguity_invalid_foreign_key_references(
    client: TestClient, test_provider_url: str
) -> None:
    org_id, conn_id, _ = _create_org_and_conn(client, test_provider_url, "Phase5D1 FK Conn")

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        # Invalid organization_id
        db.add(
            IdentityAmbiguity(
                organization_id=uuid.uuid4(),
                connection_id=conn_id,
                canonical_entity_type="customer",
                external_resource="customers",
                external_record_id="FK-1",
                candidate_entity_ids=[],
                incoming_payload_summary={},
                match_reason="manual_review_required",
                status="open",
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Invalid connection_id
        db.add(
            IdentityAmbiguity(
                organization_id=org_id,
                connection_id=uuid.uuid4(),
                canonical_entity_type="customer",
                external_resource="customers",
                external_record_id="FK-2",
                candidate_entity_ids=[],
                incoming_payload_summary={},
                match_reason="manual_review_required",
                status="open",
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Invalid resolved_by_user_id
        db.add(
            IdentityAmbiguity(
                organization_id=org_id,
                connection_id=conn_id,
                canonical_entity_type="customer",
                external_resource="customers",
                external_record_id="FK-3",
                candidate_entity_ids=[],
                incoming_payload_summary={},
                match_reason="manual_review_required",
                status="linked",
                resolved_by_user_id=uuid.uuid4(),
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_phase5d1_alembic_upgrade_downgrade_reupgrade_disposable_db(monkeypatch) -> None:
    settings = get_settings()
    base_dsn = settings.database_url.replace("postgresql+psycopg://", "postgresql://")
    admin_dsn = base_dsn.rsplit("/", 1)[0] + "/postgres"
    disp_db = f"rch_mig_5d1_{uuid.uuid4().hex[:8]}"
    disp_sa_url = settings.database_url.rsplit("/", 1)[0] + f"/{disp_db}"

    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{disp_db}"')

    monkeypatch.setenv("DATABASE_URL", disp_sa_url)
    get_settings.cache_clear()
    try:
        cfg = Config(str(pathlib.Path(__file__).resolve().parents[1] / "alembic.ini"))
        cfg.set_main_option("script_location", str(pathlib.Path(__file__).resolve().parents[1] / "alembic"))
        cfg.set_main_option("sqlalchemy.url", disp_sa_url)

        # 1. Upgrade to head (0012_phase5d_identity_ambiguity)
        command.upgrade(cfg, "head")
        engine = create_engine(disp_sa_url)
        insp = inspect(engine)
        assert "identity_ambiguities" in set(insp.get_table_names())
        cols = {c["name"] for c in insp.get_columns("identity_ambiguities")}
        assert {
            "id",
            "organization_id",
            "connection_id",
            "canonical_entity_type",
            "external_resource",
            "external_record_id",
            "candidate_entity_ids",
            "incoming_payload_summary",
            "match_reason",
            "status",
            "resolved_canonical_entity_id",
            "resolved_by_user_id",
            "resolved_at",
            "resolution_reason",
            "created_at",
            "updated_at",
        }.issubset(cols)
        idx_names = {idx["name"] for idx in insp.get_indexes("identity_ambiguities")}
        assert "uq_identity_ambiguity_open_record" in idx_names
        assert "ix_identity_ambiguities_org_status" in idx_names
        ck_names = {ck["name"] for ck in insp.get_check_constraints("identity_ambiguities")}
        assert "ck_identity_ambiguities_status" in ck_names
        assert "ck_identity_ambiguities_entity_type" in ck_names
        engine.dispose()

        # 2. Downgrade to 0011_phase5c_canonical_expansion
        command.downgrade(cfg, "0011_phase5c_canonical_expansion")
        engine2 = create_engine(disp_sa_url)
        insp2 = inspect(engine2)
        assert "identity_ambiguities" not in set(insp2.get_table_names())
        engine2.dispose()

        # 3. Re-upgrade to head
        command.upgrade(cfg, "head")
        engine3 = create_engine(disp_sa_url)
        insp3 = inspect(engine3)
        assert "identity_ambiguities" in set(insp3.get_table_names())
        engine3.dispose()
    finally:
        get_settings.cache_clear()
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                (disp_db,),
            )
            conn.execute(f'DROP DATABASE IF EXISTS "{disp_db}"')
