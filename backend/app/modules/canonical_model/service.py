from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import utcnow
from app.core.errors import NotFoundError, RCHError
from app.core.security import TenantContext
from app.core.telemetry import get_correlation_id
from app.modules.audit.service import record_audit_event
from app.modules.canonical_model.models import (
    CANONICAL_SCHEMA_VERSION,
    Contact,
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
    Reservation,
    SalesOrder,
    SalesOrderLine,
    StockMovement,
    Vendor,
)
from app.modules.canonical_model.schemas import (
    CreateCustomerRequest,
    CreateInventoryLocationRequest,
    CreateProductRequest,
    CreateSalesOrderRequest,
    CreateVendorRequest,
    ExternalRecordLinkResponse,
    UpsertInventoryBalanceRequest,
)


def _split_unknown_fields(payload: Any, sensitive_exclusions: set[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    raw_extra = dict(getattr(payload, "model_extra", None) or {})
    unknown = {k: v for k, v in raw_extra.items() if k not in sensitive_exclusions}
    extensions = {
        k: v
        for k, v in (payload.extensions or {}).items()
        if k not in sensitive_exclusions
    }
    return extensions, unknown


def _get_sensitive_exclusions(db: Session, org_id: uuid.UUID, entity_type: str) -> set[str]:
    from app.modules.governance.models import DataGovernancePolicy

    pol = db.execute(
        select(DataGovernancePolicy).where(
            DataGovernancePolicy.organization_id == org_id,
            DataGovernancePolicy.entity_type == entity_type,
        )
    ).scalar_one_or_none()
    if pol is None:
        return set()
    return {str(f) for f in (pol.sensitive_field_exclusions or [])}


def _link_external_record(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID | None,
    canonical_entity_type: str,
    canonical_entity_id: uuid.UUID,
    external_resource: str | None,
    external_record_id: str | None,
) -> None:
    if not connection_id or not external_record_id:
        return
    res_name = external_resource or canonical_entity_type
    existing = db.execute(
        select(ExternalRecordLink).where(
            ExternalRecordLink.organization_id == organization_id,
            ExternalRecordLink.connection_id == connection_id,
            ExternalRecordLink.external_resource == res_name,
            ExternalRecordLink.external_record_id == external_record_id,
        )
    ).scalar_one_or_none()
    if existing is None:
        db.add(
            ExternalRecordLink(
                organization_id=organization_id,
                connection_id=connection_id,
                canonical_entity_type=canonical_entity_type,
                canonical_entity_id=canonical_entity_id,
                external_resource=res_name,
                external_record_id=external_record_id,
                last_synced_at=utcnow(),
            )
        )
    else:
        existing.canonical_entity_id = canonical_entity_id
        existing.last_synced_at = utcnow()


def _serialize_model(obj: Any, sensitive_exclusions: set[str] | None = None) -> dict[str, Any]:
    exclusions = sensitive_exclusions or set()
    result: dict[str, Any] = {}
    for col in obj.__table__.columns:
        if col.name in exclusions:
            continue
        val = getattr(obj, col.name)
        if isinstance(val, uuid.UUID):
            result[col.name] = str(val)
        elif isinstance(val, Decimal):
            result[col.name] = float(val)
        elif hasattr(val, "isoformat"):
            result[col.name] = val.isoformat()
        else:
            result[col.name] = val
    return result


def create_customer(db: Session, ctx: TenantContext, payload: CreateCustomerRequest) -> dict[str, Any]:
    exclusions = _get_sensitive_exclusions(db, ctx.organization_id, "customer")
    extensions, unknown = _split_unknown_fields(payload, exclusions)
    provenance = {
        "ingested_at": utcnow().isoformat(),
        "correlation_id": get_correlation_id(),
        **(payload.provenance or {}),
    }
    cust = Customer(
        organization_id=ctx.organization_id,
        customer_code=payload.customer_code,
        name=payload.name,
        email=None if "email" in exclusions else payload.email,
        currency=payload.currency,
        status=payload.status,
        schema_version=CANONICAL_SCHEMA_VERSION,
        provenance=provenance,
        extensions=extensions,
        unknown_fields=unknown,
    )
    db.add(cust)
    db.flush()
    _link_external_record(
        db,
        organization_id=ctx.organization_id,
        connection_id=payload.external_connection_id,
        canonical_entity_type="customer",
        canonical_entity_id=cust.id,
        external_resource=payload.external_resource,
        external_record_id=payload.external_record_id,
    )
    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        operation="canonical.customer.create",
        result="success",
        message=f"Created canonical customer '{cust.name}'.",
        details={"customer_id": str(cust.id), "unknown_field_keys": sorted(unknown.keys())},
    )
    db.commit()
    return _serialize_model(cust, exclusions)


def create_product(db: Session, ctx: TenantContext, payload: CreateProductRequest) -> dict[str, Any]:
    exclusions = _get_sensitive_exclusions(db, ctx.organization_id, "product")
    extensions, unknown = _split_unknown_fields(payload, exclusions)
    prod = Product(
        organization_id=ctx.organization_id,
        sku=payload.sku,
        name=payload.name,
        unit_cost=payload.unit_cost,
        currency=payload.currency,
        status=payload.status,
        schema_version=CANONICAL_SCHEMA_VERSION,
        provenance={"ingested_at": utcnow().isoformat(), **(payload.provenance or {})},
        extensions=extensions,
        unknown_fields=unknown,
    )
    db.add(prod)
    db.flush()
    _link_external_record(
        db,
        organization_id=ctx.organization_id,
        connection_id=payload.external_connection_id,
        canonical_entity_type="product",
        canonical_entity_id=prod.id,
        external_resource=payload.external_resource,
        external_record_id=payload.external_record_id,
    )
    db.commit()
    return _serialize_model(prod, exclusions)


def create_location(
    db: Session, ctx: TenantContext, payload: CreateInventoryLocationRequest
) -> dict[str, Any]:
    extensions, unknown = _split_unknown_fields(payload, set())
    loc = InventoryLocation(
        organization_id=ctx.organization_id,
        code=payload.code,
        name=payload.name,
        location_type=payload.location_type,
        schema_version=CANONICAL_SCHEMA_VERSION,
        provenance={"ingested_at": utcnow().isoformat(), **(payload.provenance or {})},
        extensions=extensions,
        unknown_fields=unknown,
    )
    db.add(loc)
    db.flush()
    db.commit()
    return _serialize_model(loc)


def _parse_uuid_or_none(value: Any) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


def upsert_inventory_balance(
    db: Session, ctx: TenantContext, payload: UpsertInventoryBalanceRequest
) -> dict[str, Any]:
    from app.modules.ownership.schemas import EvaluateUpdateRequest
    from app.modules.ownership.service import evaluate_field_update

    product = db.execute(
        select(Product).where(
            Product.id == payload.product_id,
            Product.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if product is None:
        raise NotFoundError("Product", payload.product_id)

    location = db.execute(
        select(InventoryLocation).where(
            InventoryLocation.id == payload.location_id,
            InventoryLocation.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if location is None:
        raise NotFoundError("InventoryLocation", payload.location_id)

    extensions, unknown = _split_unknown_fields(payload, set())
    avail = (
        payload.available_qty
        if payload.available_qty is not None
        else payload.on_hand_qty - payload.reserved_qty
    )
    if payload.on_hand_qty < 0 or payload.reserved_qty < 0 or avail < 0:
        raise RCHError(
            status_code=422,
            error_category="validation_error",
            code="negative_inventory_quantity",
            message="Inventory quantities (on_hand_qty, reserved_qty, available_qty) must be non-negative.",
        )

    stmt = (
        select(InventoryBalance)
        .where(
            InventoryBalance.organization_id == ctx.organization_id,
            InventoryBalance.product_id == payload.product_id,
            InventoryBalance.location_id == payload.location_id,
        )
        .with_for_update()
    )
    existing = db.execute(stmt).scalar_one_or_none()

    created = False
    if existing is None:
        candidate = InventoryBalance(
            organization_id=ctx.organization_id,
            product_id=payload.product_id,
            location_id=payload.location_id,
            on_hand_qty=payload.on_hand_qty,
            reserved_qty=payload.reserved_qty,
            available_qty=avail,
            as_of_timestamp=utcnow(),
            schema_version=CANONICAL_SCHEMA_VERSION,
            provenance={"ingested_at": utcnow().isoformat(), **(payload.provenance or {})},
            extensions=extensions,
            unknown_fields=unknown,
        )
        try:
            with db.begin_nested():
                db.add(candidate)
                db.flush()
            existing = candidate
            created = True
        except IntegrityError:
            existing = db.execute(stmt).scalar_one_or_none()
            if existing is None:
                raise

    if not created:
        existing_src = _parse_uuid_or_none((existing.provenance or {}).get("source_connection_id"))
        incoming_src = _parse_uuid_or_none((payload.provenance or {}).get("source_connection_id"))
        incoming_fields = {
            "on_hand_qty": payload.on_hand_qty,
            "reserved_qty": payload.reserved_qty,
            "available_qty": avail,
        }
        for field_name, incoming_val in incoming_fields.items():
            existing_val = getattr(existing, field_name)
            if Decimal(str(existing_val)) == Decimal(str(incoming_val)):
                continue
            decision = evaluate_field_update(
                db,
                organization_id=ctx.organization_id,
                actor_user_id=ctx.user_id,
                req=EvaluateUpdateRequest(
                    entity_type="inventory_balance",
                    entity_id=str(existing.id),
                    field_name=field_name,
                    existing_value=float(existing_val),
                    incoming_value=float(incoming_val),
                    existing_source_connection_id=existing_src,
                    incoming_source_connection_id=incoming_src,
                    existing_updated_at=existing.as_of_timestamp,
                    incoming_updated_at=utcnow(),
                    incoming_timestamp_reliable=True,
                ),
                commit=False,
            )
            if decision.decision != "apply_incoming":
                db.rollback()
                raise RCHError(
                    status_code=409,
                    error_category="ownership_conflict",
                    code="ownership_policy_violation",
                    message=decision.reason,
                    details={
                        "field_name": field_name,
                        "decision": decision.decision,
                        "conflict_id": str(decision.conflict_id) if decision.conflict_id else None,
                    },
                )

        existing.on_hand_qty = payload.on_hand_qty
        existing.reserved_qty = payload.reserved_qty
        existing.available_qty = avail
        existing.as_of_timestamp = utcnow()
        if payload.provenance:
            existing.provenance = {**(existing.provenance or {}), **payload.provenance}
        existing.extensions = {**existing.extensions, **extensions}
        existing.unknown_fields = {**existing.unknown_fields, **unknown}
    db.flush()
    db.commit()
    from app.modules.governance.history_service import record_inventory_snapshot

    prod_obj = db.get(Product, existing.product_id)
    unit_val = (
        getattr(payload, "uom", None)
        or getattr(existing, "uom", None)
        or (existing.unknown_fields or {}).get("uom")
        or (existing.extensions or {}).get("uom")
        or (prod_obj.uom if prod_obj else None)
        or ((prod_obj.unknown_fields or {}).get("uom") if prod_obj else None)
    )
    record_inventory_snapshot(
        db,
        organization_id=ctx.organization_id,
        product_id=existing.product_id,
        location_id=existing.location_id,
        idempotency_key=f"inv:{existing.id}:{existing.as_of_timestamp.isoformat()}",
        on_hand_qty=existing.on_hand_qty,
        reserved_qty=existing.reserved_qty,
        available_qty=existing.available_qty,
        unit=unit_val,
        collection_method="canonical_upsert",
        observation_at=existing.as_of_timestamp,
    )
    db.commit()
    return _serialize_model(existing)


def create_vendor(db: Session, ctx: TenantContext, payload: CreateVendorRequest) -> dict[str, Any]:
    extensions, unknown = _split_unknown_fields(payload, set())
    vendor = Vendor(
        organization_id=ctx.organization_id,
        vendor_code=payload.vendor_code,
        name=payload.name,
        contact_email=payload.contact_email,
        status=payload.status,
        schema_version=CANONICAL_SCHEMA_VERSION,
        provenance={"ingested_at": utcnow().isoformat(), **(payload.provenance or {})},
        extensions=extensions,
        unknown_fields=unknown,
    )
    db.add(vendor)
    db.flush()
    db.commit()
    return _serialize_model(vendor)


def create_sales_order(
    db: Session, ctx: TenantContext, payload: CreateSalesOrderRequest
) -> dict[str, Any]:
    extensions, unknown = _split_unknown_fields(payload, set())
    total = sum((line.quantity * line.unit_price for line in payload.lines), Decimal("0"))
    order = SalesOrder(
        organization_id=ctx.organization_id,
        customer_id=payload.customer_id,
        order_number=payload.order_number,
        status=payload.status,
        total_amount=total,
        currency=payload.currency,
        schema_version=CANONICAL_SCHEMA_VERSION,
        provenance={"ingested_at": utcnow().isoformat(), **(payload.provenance or {})},
        extensions=extensions,
        unknown_fields=unknown,
    )
    db.add(order)
    db.flush()

    created_lines: list[dict[str, Any]] = []
    seen_line_numbers: set[int] = set()
    for idx, line in enumerate(payload.lines, start=1):
        line_num = line.line_number if line.line_number is not None else idx
        if line_num in seen_line_numbers:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="duplicate_line_number",
                message=f"Duplicate line_number '{line_num}' in sales order.",
            )
        seen_line_numbers.add(line_num)

        prod_uom: str | None = None
        if line.product_id is not None:
            prod = db.execute(
                select(Product).where(
                    Product.id == line.product_id,
                    Product.organization_id == ctx.organization_id,
                )
            ).scalar_one_or_none()
            if prod is None:
                raise NotFoundError("Product", line.product_id)
            prod_uom = prod.uom

        row = SalesOrderLine(
            organization_id=ctx.organization_id,
            sales_order_id=order.id,
            line_number=line_num,
            product_id=line.product_id,
            sku=line.sku,
            uom=line.uom or prod_uom,
            quantity=line.quantity,
            unit_price=line.unit_price,
            schema_version=CANONICAL_SCHEMA_VERSION,
        )
        db.add(row)
        db.flush()
        created_lines.append(_serialize_model(row))

    _link_external_record(
        db,
        organization_id=ctx.organization_id,
        connection_id=payload.external_connection_id,
        canonical_entity_type="sales_order",
        canonical_entity_id=order.id,
        external_resource=payload.external_resource,
        external_record_id=payload.external_record_id,
    )
    db.commit()
    out = _serialize_model(order)
    out["lines"] = created_lines
    return out


ENTITY_MODEL_MAP = {
    "customers": (Customer, "customer"),
    "contacts": (Contact, "contact"),
    "products": (Product, "product"),
    "inventory-locations": (InventoryLocation, "inventory_location"),
    "inventory-balances": (InventoryBalance, "inventory_balance"),
    "stock-movements": (StockMovement, "stock_movement"),
    "reservations": (Reservation, "reservation"),
    "sales-orders": (SalesOrder, "sales_order"),
    "sales-order-lines": (SalesOrderLine, "sales_order_line"),
    "vendors": (Vendor, "vendor"),
    "purchase-requests": (PurchaseRequest, "purchase_request"),
    "purchase-order-references": (PurchaseOrderReference, "purchase_order_reference"),
    "purchase-order-lines": (PurchaseOrderLine, "purchase_order_line"),
    "goods-receipts": (GoodsReceipt, "goods_receipt"),
    "goods-receipt-lines": (GoodsReceiptLine, "goods_receipt_line"),
}


def list_canonical_entities(db: Session, ctx: TenantContext, resource_slug: str) -> list[dict[str, Any]]:
    model_cls, entity_type = ENTITY_MODEL_MAP[resource_slug]
    exclusions = _get_sensitive_exclusions(db, ctx.organization_id, entity_type)
    rows = (
        db.execute(
            select(model_cls)
            .where(model_cls.organization_id == ctx.organization_id)
            .order_by(model_cls.created_at.desc())
        )
        .scalars()
        .all()
    )
    return [_serialize_model(r, exclusions) for r in rows]


def list_external_links(db: Session, ctx: TenantContext) -> list[ExternalRecordLinkResponse]:
    rows = (
        db.execute(
            select(ExternalRecordLink)
            .where(ExternalRecordLink.organization_id == ctx.organization_id)
            .order_by(ExternalRecordLink.last_synced_at.desc())
        )
        .scalars()
        .all()
    )
    return [
        ExternalRecordLinkResponse(
            id=r.id,
            organization_id=r.organization_id,
            connection_id=r.connection_id,
            canonical_entity_type=r.canonical_entity_type,
            canonical_entity_id=r.canonical_entity_id,
            external_resource=r.external_resource,
            external_record_id=r.external_record_id,
            provider_reference=r.provider_reference,
            last_synced_hash=r.last_synced_hash,
            last_synced_at=r.last_synced_at,
        )
        for r in rows
    ]
