from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import utcnow
from app.core.security import TenantContext
from app.modules.canonical_model.models import (
    Customer,
    ExternalRecordLink,
    GoodsReceipt,
    InventoryBalance,
    InventoryLocation,
    Product,
    PurchaseOrderReference,
    PurchaseRequest,
    SalesOrder,
    StockMovement,
    Vendor,
)
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.governance.models import (
    DataGovernancePolicy,
    DeletionTombstone,
    HistoricalBusinessEvent,
    InventorySnapshot,
)
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.mapping_engine.models import FieldMapping

UNIT_NORMALIZATION_MAP: dict[str, str] = {
    "ea": "each",
    "each": "each",
    "pc": "each",
    "pcs": "each",
    "piece": "each",
    "pieces": "each",
    "unit": "each",
    "units": "each",
    "kg": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "g": "g",
    "gram": "g",
    "grams": "g",
    "l": "l",
    "liter": "l",
    "liters": "l",
    "box": "box",
    "boxes": "box",
}

ENTITY_DOMAIN_MAP: dict[str, str] = {
    "sales_order": "sales",
    "sales_order_line": "sales",
    "customer": "sales",
    "contact": "sales",
    "product": "product",
    "inventory_balance": "inventory",
    "inventory_location": "inventory",
    "stock_movement": "inventory",
    "reservation": "inventory",
    "vendor": "procurement",
    "purchase_request": "procurement",
    "purchase_order_reference": "procurement",
    "purchase_order_line": "procurement",
    "goods_receipt": "procurement",
    "goods_receipt_line": "procurement",
}


def normalize_unit(unit: str | None) -> tuple[str | None, str | None]:
    if not unit or not str(unit).strip():
        return None, None
    orig = str(unit).strip()
    norm = UNIT_NORMALIZATION_MAP.get(orig.lower(), orig.lower())
    return orig, norm


def is_tombstoned(
    db: Session,
    *,
    organization_id: uuid.UUID,
    canonical_entity_type: str | None = None,
    canonical_entity_id: uuid.UUID | None = None,
    external_record_id: str | None = None,
) -> bool:
    if external_record_id:
        found = db.execute(
            select(DeletionTombstone.id).where(
                DeletionTombstone.organization_id == organization_id,
                DeletionTombstone.external_record_id == external_record_id,
            )
        ).scalar_one_or_none()
        if found is not None:
            return True
    if canonical_entity_type and canonical_entity_id:
        found = db.execute(
            select(DeletionTombstone.id).where(
                DeletionTombstone.organization_id == organization_id,
                DeletionTombstone.canonical_entity_type == canonical_entity_type,
                DeletionTombstone.canonical_entity_id == canonical_entity_id,
            )
        ).scalar_one_or_none()
        if found is not None:
            return True
    return False


def record_historical_event(
    db: Session,
    *,
    organization_id: uuid.UUID,
    domain: str,
    event_type: str,
    canonical_entity_type: str,
    idempotency_key: str,
    canonical_entity_id: uuid.UUID | None = None,
    product_id: uuid.UUID | None = None,
    location_id: uuid.UUID | None = None,
    sku: str | None = None,
    source_connection_id: uuid.UUID | None = None,
    provider_key: str | None = None,
    external_record_id: str | None = None,
    collection_method: str = "sync",
    observation_at: datetime | None = None,
    quantity: Decimal | float | None = None,
    unit: str | None = None,
    unit_price: Decimal | float | None = None,
    currency: str | None = None,
    payload: dict[str, Any] | None = None,
) -> HistoricalBusinessEvent | None:
    if is_tombstoned(
        db,
        organization_id=organization_id,
        canonical_entity_type=canonical_entity_type,
        canonical_entity_id=canonical_entity_id,
        external_record_id=external_record_id,
    ):
        return None

    existing = db.execute(
        select(HistoricalBusinessEvent).where(
            HistoricalBusinessEvent.organization_id == organization_id,
            HistoricalBusinessEvent.idempotency_key == idempotency_key,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    ingested = utcnow()
    issues: list[str] = []
    if observation_at is None:
        obs = ingested
        issues.append("missing_observation_timestamp")
    else:
        obs = observation_at if observation_at.tzinfo else observation_at.replace(tzinfo=timezone.utc)

    is_late = obs < (ingested - timedelta(hours=24))
    if is_late:
        issues.append("late_arriving_event")

    if domain in ("sales", "product", "inventory") and product_id is None and not sku:
        issues.append("missing_product_identifier")

    qty_dec = Decimal(str(quantity)) if quantity is not None else None
    if qty_dec is not None and qty_dec < 0 and event_type not in ("stock_adjustment", "stock_deduction"):
        issues.append("invalid_negative_quantity")

    if unit_price is not None and not currency:
        issues.append("missing_currency")

    orig_unit, norm_unit = normalize_unit(unit)
    if orig_unit and orig_unit.lower() not in UNIT_NORMALIZATION_MAP:
        issues.append("unrecognized_unit")

    if any(i in ("invalid_negative_quantity", "missing_product_identifier") for i in issues):
        q_status = "quarantined"
    elif issues:
        q_status = "warning"
    else:
        q_status = "valid"

    row = HistoricalBusinessEvent(
        organization_id=organization_id,
        domain=domain,
        event_type=event_type,
        canonical_entity_type=canonical_entity_type,
        canonical_entity_id=canonical_entity_id,
        product_id=product_id,
        location_id=location_id,
        sku=sku,
        source_connection_id=source_connection_id,
        provider_key=provider_key,
        external_record_id=external_record_id,
        collection_method=collection_method,
        idempotency_key=idempotency_key,
        observation_at=obs,
        ingested_at=ingested,
        is_late_event=is_late,
        quantity=qty_dec,
        original_unit=orig_unit,
        normalized_unit=norm_unit,
        unit_price=Decimal(str(unit_price)) if unit_price is not None else None,
        currency=currency,
        data_quality_status=q_status,
        quality_issues=issues,
        payload=payload or {},
    )
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        return db.execute(
            select(HistoricalBusinessEvent).where(
                HistoricalBusinessEvent.organization_id == organization_id,
                HistoricalBusinessEvent.idempotency_key == idempotency_key,
            )
        ).scalar_one_or_none()
    return row


def record_inventory_snapshot(
    db: Session,
    *,
    organization_id: uuid.UUID,
    product_id: uuid.UUID,
    idempotency_key: str,
    on_hand_qty: Decimal | float,
    reserved_qty: Decimal | float,
    available_qty: Decimal | float,
    location_id: uuid.UUID | None = None,
    sku: str | None = None,
    incoming_qty: Decimal | float = 0,
    damaged_qty: Decimal | float = 0,
    blocked_qty: Decimal | float = 0,
    unit: str | None = None,
    source_connection_id: uuid.UUID | None = None,
    provider_key: str | None = None,
    external_record_id: str | None = None,
    collection_method: str = "snapshot",
    observation_at: datetime | None = None,
) -> InventorySnapshot | None:
    if is_tombstoned(
        db,
        organization_id=organization_id,
        canonical_entity_type="inventory_balance",
        external_record_id=external_record_id,
    ):
        return None

    existing = db.execute(
        select(InventorySnapshot).where(
            InventorySnapshot.organization_id == organization_id,
            InventorySnapshot.idempotency_key == idempotency_key,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    ingested = utcnow()
    obs = (
        (observation_at if observation_at.tzinfo else observation_at.replace(tzinfo=timezone.utc))
        if observation_at is not None
        else ingested
    )
    issues: list[str] = []
    if observation_at is None:
        issues.append("missing_observation_timestamp")
    if location_id is None:
        issues.append("missing_location_identifier")
    on_hand = Decimal(str(on_hand_qty))
    reserved = Decimal(str(reserved_qty))
    available = Decimal(str(available_qty))
    if on_hand < 0 or reserved < 0 or available < 0:
        issues.append("invalid_negative_quantity")

    orig_unit, norm_unit = normalize_unit(unit)
    q_status = "quarantined" if "invalid_negative_quantity" in issues else ("warning" if issues else "valid")

    snap = InventorySnapshot(
        organization_id=organization_id,
        product_id=product_id,
        location_id=location_id,
        sku=sku,
        on_hand_qty=on_hand,
        reserved_qty=reserved,
        available_qty=available,
        incoming_qty=Decimal(str(incoming_qty)),
        damaged_qty=Decimal(str(damaged_qty)),
        blocked_qty=Decimal(str(blocked_qty)),
        original_unit=orig_unit,
        normalized_unit=norm_unit,
        source_connection_id=source_connection_id,
        provider_key=provider_key,
        external_record_id=external_record_id,
        collection_method=collection_method,
        idempotency_key=idempotency_key,
        observation_at=obs,
        ingested_at=ingested,
        data_quality_status=q_status,
        quality_issues=issues,
    )
    try:
        with db.begin_nested():
            db.add(snap)
            db.flush()
    except IntegrityError:
        return db.execute(
            select(InventorySnapshot).where(
                InventorySnapshot.organization_id == organization_id,
                InventorySnapshot.idempotency_key == idempotency_key,
            )
        ).scalar_one_or_none()
    return snap


def get_collected_data(
    db: Session,
    ctx: TenantContext,
    *,
    provider: str | None = None,
    connection_id: uuid.UUID | None = None,
    resource: str | None = None,
    canonical_entity: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    category: str | None = None,
    purpose: str | None = None,
    quality_status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    stmt = (
        select(ExternalRecordLink, IntegrationConnection, ConnectorManifest.connector_key)
        .join(IntegrationConnection, IntegrationConnection.id == ExternalRecordLink.connection_id)
        .outerjoin(
            ConnectorManifest,
            ConnectorManifest.id == IntegrationConnection.connector_manifest_id,
        )
        .where(ExternalRecordLink.organization_id == ctx.organization_id)
        .order_by(ExternalRecordLink.last_synced_at.desc())
    )
    if connection_id is not None:
        stmt = stmt.where(ExternalRecordLink.connection_id == connection_id)
    if resource:
        stmt = stmt.where(ExternalRecordLink.external_resource == resource)
    if canonical_entity:
        stmt = stmt.where(ExternalRecordLink.canonical_entity_type == canonical_entity)
    if provider:
        stmt = stmt.where(ConnectorManifest.connector_key == provider)
    if date_from is not None:
        stmt = stmt.where(ExternalRecordLink.last_synced_at >= date_from)
    if date_to is not None:
        stmt = stmt.where(ExternalRecordLink.last_synced_at <= date_to)

    all_rows = db.execute(stmt).all()

    # Load policies and mappings for this tenant
    policies = {
        p.entity_type: p
        for p in db.execute(
            select(DataGovernancePolicy).where(
                DataGovernancePolicy.organization_id == ctx.organization_id
            )
        ).scalars().all()
    }
    mappings = db.execute(
        select(FieldMapping).where(
            FieldMapping.organization_id == ctx.organization_id,
            FieldMapping.status == "active",
        )
    ).scalars().all()
    mapping_fields_by_key: dict[tuple[uuid.UUID, str], list[str]] = {}
    for m in mappings:
        fields = [str(r.get("target_field")) for r in (m.rules or []) if isinstance(r, dict) and r.get("target_field")]
        mapping_fields_by_key[(m.connection_id, m.canonical_entity_type)] = fields

    hist_counts = dict(
        db.execute(
            select(HistoricalBusinessEvent.canonical_entity_id, func.count())
            .where(
                HistoricalBusinessEvent.organization_id == ctx.organization_id,
                HistoricalBusinessEvent.canonical_entity_id.is_not(None),
            )
            .group_by(HistoricalBusinessEvent.canonical_entity_id)
        ).all()
    )
    quality_by_entity = dict(
        db.execute(
            select(HistoricalBusinessEvent.canonical_entity_id, HistoricalBusinessEvent.data_quality_status)
            .where(
                HistoricalBusinessEvent.organization_id == ctx.organization_id,
                HistoricalBusinessEvent.canonical_entity_id.is_not(None),
            )
            .order_by(HistoricalBusinessEvent.ingested_at.asc())
        ).all()
    )

    items: list[dict[str, Any]] = []
    for link, conn, provider_key in all_rows:
        ent_type = link.canonical_entity_type
        domain = ENTITY_DOMAIN_MAP.get(ent_type, "other")
        if category and domain != category:
            continue

        pol = policies.get(ent_type)
        exclusions = set(pol.sensitive_field_exclusions) if pol else set()
        raw_fields = mapping_fields_by_key.get((conn.id, ent_type), [])
        mapped_fields = [f for f in raw_fields if f not in exclusions]
        ai_auth = bool(pol.ai_processing_authorized) if pol else False
        ai_purposes = list(pol.ai_allowed_purposes) if pol else []
        coll_purpose = "operational_integration+ai_authorized" if ai_auth else "operational_integration"
        if purpose and purpose != coll_purpose and not (purpose == "ai" and ai_auth) and not (purpose == "operational" and not ai_auth):
            continue

        q_status = quality_by_entity.get(link.canonical_entity_id, "valid")
        if quality_status and q_status != quality_status:
            continue

        items.append(
            {
                "link_id": link.id,
                "provider": provider_key,
                "connection_id": conn.id,
                "connection_name": conn.name,
                "resource": link.external_resource,
                "external_record_id": link.external_record_id,
                "canonical_entity": ent_type,
                "canonical_entity_id": link.canonical_entity_id,
                "mapped_fields": mapped_fields,
                "historical_records_count": int(hist_counts.get(link.canonical_entity_id, 0)),
                "last_synchronized_at": link.last_synced_at,
                "collection_frequency": "polling_or_webhook",
                "source_of_truth": conn.name,
                "collection_purpose": coll_purpose,
                "ai_processing_authorized": ai_auth,
                "ai_allowed_purposes": ai_purposes,
                "data_quality_status": q_status,
                "retention_days": pol.retention_days if pol else 365,
                "export_eligible": True,
                "deletion_eligible": True,
            }
        )

    total = len(items)
    sliced = items[offset : offset + limit]
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": sliced,
    }


def get_historical_coverage(db: Session, ctx: TenantContext) -> dict[str, Any]:
    org_id = ctx.organization_id
    canonical_count = 0
    for model in (Customer, Product, InventoryLocation, InventoryBalance, SalesOrder, Vendor, PurchaseRequest, PurchaseOrderReference, GoodsReceipt):
        canonical_count += db.execute(select(func.count()).select_from(model).where(model.organization_id == org_id)).scalar_one()

    hist_count = db.execute(
        select(func.count()).select_from(HistoricalBusinessEvent).where(HistoricalBusinessEvent.organization_id == org_id)
    ).scalar_one()
    snap_count = db.execute(
        select(func.count()).select_from(InventorySnapshot).where(InventorySnapshot.organization_id == org_id)
    ).scalar_one()
    conn_count = db.execute(
        select(func.count()).select_from(IntegrationConnection).where(IntegrationConnection.organization_id == org_id)
    ).scalar_one()
    quality_issues_count = db.execute(
        select(func.count())
        .select_from(HistoricalBusinessEvent)
        .where(
            HistoricalBusinessEvent.organization_id == org_id,
            HistoricalBusinessEvent.data_quality_status != "valid",
        )
    ).scalar_one() + db.execute(
        select(func.count())
        .select_from(InventorySnapshot)
        .where(
            InventorySnapshot.organization_id == org_id,
            InventorySnapshot.data_quality_status != "valid",
        )
    ).scalar_one()

    policies = db.execute(
        select(DataGovernancePolicy).where(DataGovernancePolicy.organization_id == org_id)
    ).scalars().all()
    pol_entities = {p.entity_type for p in policies}
    core_entities = {"customer", "product", "inventory_balance", "sales_order", "purchase_order_reference", "goods_receipt"}
    missing_gov = len(core_entities - pol_entities)
    ai_authorized_entities = sorted(p.entity_type for p in policies if p.ai_processing_authorized)

    domains: dict[str, dict[str, Any]] = {}
    latest_overall: datetime | None = None
    for domain in ("sales", "product", "inventory", "procurement"):
        row = db.execute(
            select(
                func.count(),
                func.min(HistoricalBusinessEvent.observation_at),
                func.max(HistoricalBusinessEvent.observation_at),
            ).where(
                HistoricalBusinessEvent.organization_id == org_id,
                HistoricalBusinessEvent.domain == domain,
            )
        ).one()
        cnt, min_obs, max_obs = int(row[0]), row[1], row[2]
        if domain == "inventory":
            snap_row = db.execute(
                select(
                    func.count(),
                    func.min(InventorySnapshot.observation_at),
                    func.max(InventorySnapshot.observation_at),
                ).where(InventorySnapshot.organization_id == org_id)
            ).one()
            cnt += int(snap_row[0])
            if snap_row[1] and (min_obs is None or snap_row[1] < min_obs):
                min_obs = snap_row[1]
            if snap_row[2] and (max_obs is None or snap_row[2] > max_obs):
                max_obs = snap_row[2]
        if max_obs and (latest_overall is None or max_obs > latest_overall):
            latest_overall = max_obs
        domains[domain] = {
            "records_count": cnt,
            "earliest_observation_at": min_obs.isoformat() if min_obs else None,
            "latest_observation_at": max_obs.isoformat() if max_obs else None,
        }

    return {
        "canonical_records_count": canonical_count,
        "historical_events_count": hist_count,
        "inventory_snapshots_count": snap_count,
        "connected_sources_count": conn_count,
        "data_quality_issues_count": quality_issues_count,
        "missing_governance_policies_count": missing_gov,
        "latest_collection_at": latest_overall,
        "domains": domains,
        "ai_authorized_entities": ai_authorized_entities,
    }


def list_historical_events(
    db: Session,
    ctx: TenantContext,
    *,
    domain: str | None = None,
    quality_status: str | None = None,
    limit: int = 50,
) -> list[HistoricalBusinessEvent]:
    stmt = (
        select(HistoricalBusinessEvent)
        .where(HistoricalBusinessEvent.organization_id == ctx.organization_id)
        .order_by(HistoricalBusinessEvent.observation_at.desc())
        .limit(limit)
    )
    if domain:
        stmt = stmt.where(HistoricalBusinessEvent.domain == domain)
    if quality_status:
        stmt = stmt.where(HistoricalBusinessEvent.data_quality_status == quality_status)
    return list(db.execute(stmt).scalars().all())


def list_inventory_snapshots(
    db: Session,
    ctx: TenantContext,
    *,
    product_id: uuid.UUID | None = None,
    limit: int = 50,
) -> list[InventorySnapshot]:
    stmt = (
        select(InventorySnapshot)
        .where(InventorySnapshot.organization_id == ctx.organization_id)
        .order_by(InventorySnapshot.observation_at.desc())
        .limit(limit)
    )
    if product_id is not None:
        stmt = stmt.where(InventorySnapshot.product_id == product_id)
    return list(db.execute(stmt).scalars().all())
