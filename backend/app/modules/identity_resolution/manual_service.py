"""Manual identity resolution, external link management, and safe sync replay (Phase 5D.3)."""
from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import utcnow
from app.core.errors import ConflictError, NotFoundError, RCHError
from app.core.security import TenantContext
from app.modules.audit.service import record_audit_event
from app.modules.canonical_model.models import (
    CANONICAL_SCHEMA_VERSION,
    Contact,
    Customer,
    ExternalRecordLink,
    GoodsReceipt,
    GoodsReceiptLine,
    IDENTITY_AMBIGUITY_ENTITY_TYPES,
    IDENTITY_AMBIGUITY_STATUSES,
    IdentityAmbiguity,
    InventoryBalance,
    InventoryLocation,
    Product,
    PurchaseOrderLine,
    PurchaseOrderReference,
    SalesOrder,
    Vendor,
)
from app.modules.canonical_model.schemas import ExternalRecordLinkResponse
from app.modules.identity_resolution.schemas import (
    IdentityAmbiguityListResponse,
    IdentityAmbiguityResponse,
    ManualLinkRequest,
    ResolveAmbiguityRequest,
    ResolveAmbiguityResponse,
    UnlinkExternalLinkResponse,
)
from app.modules.identity_resolution.service import (
    check_product_compatibility,
    normalize_code,
    normalize_email,
)
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.ownership.schemas import EvaluateUpdateRequest
from app.modules.ownership.service import evaluate_field_update
from app.modules.sync_engine.models import SyncEvent

_CANONICAL_ENTITY_MODELS: dict[str, type[Any]] = {
    "customer": Customer,
    "contact": Contact,
    "product": Product,
    "vendor": Vendor,
    "inventory_location": InventoryLocation,
    "inventory_balance": InventoryBalance,
    "sales_order": SalesOrder,
    "purchase_order_reference": PurchaseOrderReference,
    "purchase_order_line": PurchaseOrderLine,
    "goods_receipt": GoodsReceipt,
    "goods_receipt_line": GoodsReceiptLine,
}


def _to_ambiguity_response(row: IdentityAmbiguity) -> IdentityAmbiguityResponse:
    return IdentityAmbiguityResponse(
        id=row.id,
        organization_id=row.organization_id,
        connection_id=row.connection_id,
        canonical_entity_type=row.canonical_entity_type,
        external_resource=row.external_resource,
        external_record_id=row.external_record_id,
        candidate_entity_ids=list(row.candidate_entity_ids or []),
        incoming_payload_summary=dict(row.incoming_payload_summary or {}),
        match_reason=row.match_reason,
        status=row.status,
        resolved_canonical_entity_id=row.resolved_canonical_entity_id,
        resolved_by_user_id=row.resolved_by_user_id,
        resolved_at=row.resolved_at,
        resolution_reason=row.resolution_reason,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _validation_error(code: str, message: str) -> RCHError:
    return RCHError(
        status_code=422,
        error_category="validation_error",
        code=code,
        message=message,
    )


def _get_tenant_connection(db: Session, organization_id: uuid.UUID, connection_id: uuid.UUID) -> IntegrationConnection:
    conn = db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.id == connection_id,
            IntegrationConnection.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    if conn is None:
        raise NotFoundError("IntegrationConnection", connection_id)
    return conn


def _get_tenant_canonical_entity(
    db: Session,
    *,
    organization_id: uuid.UUID,
    canonical_entity_type: str,
    canonical_entity_id: uuid.UUID,
) -> Any:
    model_cls = _CANONICAL_ENTITY_MODELS.get(canonical_entity_type)
    if model_cls is None:
        raise _validation_error(
            "invalid_canonical_entity_type",
            f"Unsupported canonical entity type '{canonical_entity_type}'.",
        )
    entity = db.execute(
        select(model_cls).where(
            model_cls.id == canonical_entity_id,
            model_cls.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    if entity is None:
        raise NotFoundError(canonical_entity_type, canonical_entity_id)
    return entity


def _parse_iso_dt(value: Any) -> Any:
    from datetime import datetime

    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _parse_uuid_or_none(value: Any) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return uuid.UUID(value.strip())
        except ValueError:
            return None
    return None


def _apply_owned_summary_updates(
    db: Session,
    *,
    organization_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    connection_id: uuid.UUID,
    entity_type: str,
    entity: Any,
    summary: dict[str, Any],
    incoming_updated_at: Any = None,
) -> None:
    """Apply incoming summary fields to an existing canonical entity via Phase 5A ownership evaluation."""
    existing_src = _parse_uuid_or_none((getattr(entity, "provenance", None) or {}).get("source_connection_id"))
    existing_dt = getattr(entity, "as_of_timestamp", None) or getattr(entity, "updated_at", None)
    incoming_dt = _parse_iso_dt(incoming_updated_at)

    updatable_fields: dict[str, tuple[str, ...]] = {
        "customer": ("customer_code", "name", "email", "currency", "status"),
        "contact": ("first_name", "last_name", "full_name", "email", "phone", "job_title", "status"),
        "product": ("name", "product_type", "uom", "currency", "status"),
        "vendor": ("name", "contact_email", "phone", "currency", "status"),
    }
    for field_name in updatable_fields.get(entity_type, ()):
        incoming_val = summary.get(field_name)
        if incoming_val is None or incoming_val == "":
            continue
        if field_name in ("email", "contact_email"):
            incoming_val = normalize_email(incoming_val)
        elif field_name in ("customer_code",):
            incoming_val = normalize_code(incoming_val)
        current_val = getattr(entity, field_name, None)
        eval_res = evaluate_field_update(
            db,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            req=EvaluateUpdateRequest(
                entity_type=entity_type,
                entity_id=str(entity.id),
                field_name=field_name,
                existing_value=current_val,
                incoming_value=incoming_val,
                existing_source_connection_id=existing_src,
                incoming_source_connection_id=connection_id,
                existing_updated_at=existing_dt,
                incoming_updated_at=incoming_dt,
                incoming_timestamp_reliable=incoming_dt is not None,
            ),
            commit=False,
        )
        if eval_res.decision == "apply_incoming":
            setattr(entity, field_name, incoming_val)


def list_identity_ambiguities(
    db: Session,
    ctx: TenantContext,
    *,
    status_filter: str | None = None,
    entity_type_filter: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> IdentityAmbiguityListResponse:
    filters = [IdentityAmbiguity.organization_id == ctx.organization_id]
    if status_filter is not None:
        if status_filter not in IDENTITY_AMBIGUITY_STATUSES:
            raise _validation_error("invalid_ambiguity_status", f"Invalid status '{status_filter}'.")
        filters.append(IdentityAmbiguity.status == status_filter)
    if entity_type_filter is not None:
        if entity_type_filter not in IDENTITY_AMBIGUITY_ENTITY_TYPES:
            raise _validation_error("invalid_entity_type", f"Invalid entity_type '{entity_type_filter}'.")
        filters.append(IdentityAmbiguity.canonical_entity_type == entity_type_filter)

    total = db.execute(select(func.count()).select_from(IdentityAmbiguity).where(*filters)).scalar_one()
    rows = (
        db.execute(
            select(IdentityAmbiguity)
            .where(*filters)
            .order_by(IdentityAmbiguity.created_at.desc())
            .limit(min(max(limit, 1), 200))
            .offset(max(offset, 0))
        )
        .scalars()
        .all()
    )
    return IdentityAmbiguityListResponse(
        items=[_to_ambiguity_response(r) for r in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


def resolve_identity_ambiguity(
    db: Session,
    ctx: TenantContext,
    ambiguity_id: uuid.UUID,
    payload: ResolveAmbiguityRequest,
) -> ResolveAmbiguityResponse:
    """Resolve an open IdentityAmbiguity and safely replay any awaiting_review SyncEvents."""
    ambiguity = db.execute(
        select(IdentityAmbiguity)
        .where(
            IdentityAmbiguity.id == ambiguity_id,
            IdentityAmbiguity.organization_id == ctx.organization_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if ambiguity is None:
        raise NotFoundError("IdentityAmbiguity", ambiguity_id)

    _get_tenant_connection(db, ctx.organization_id, ambiguity.connection_id)

    if ambiguity.status != "open":
        raise ConflictError(f"IdentityAmbiguity '{ambiguity_id}' is already resolved with status '{ambiguity.status}'.")

    summary = dict(ambiguity.incoming_payload_summary or {})
    ext_link: ExternalRecordLink | None = None
    canonical_entity_id: uuid.UUID | None = None
    previous_link_id: uuid.UUID | None = None

    existing_link = db.execute(
        select(ExternalRecordLink).where(
            ExternalRecordLink.organization_id == ctx.organization_id,
            ExternalRecordLink.connection_id == ambiguity.connection_id,
            ExternalRecordLink.external_resource == ambiguity.external_resource,
            ExternalRecordLink.external_record_id == ambiguity.external_record_id,
        )
    ).scalar_one_or_none()

    if payload.action == "link_existing":
        if payload.target_canonical_entity_id is None:
            raise _validation_error("missing_target_entity", "target_canonical_entity_id is required for link_existing.")
        target = _get_tenant_canonical_entity(
            db,
            organization_id=ctx.organization_id,
            canonical_entity_type=ambiguity.canonical_entity_type,
            canonical_entity_id=payload.target_canonical_entity_id,
        )
        if ambiguity.canonical_entity_type == "product":
            ok, compat_reason = check_product_compatibility(
                candidate=target,
                canonical_data=summary,
                extensions=summary.get("extensions") if isinstance(summary.get("extensions"), dict) else None,
            )
            if not ok:
                raise ConflictError(f"Target product is incompatible with incoming record ({compat_reason}).")

        if existing_link is not None:
            if existing_link.canonical_entity_id != target.id or existing_link.canonical_entity_type != ambiguity.canonical_entity_type:
                raise ConflictError(
                    "External record is already linked to a different canonical entity; unlink it explicitly first."
                )
            ext_link = existing_link
        else:
            ext_link = ExternalRecordLink(
                organization_id=ctx.organization_id,
                connection_id=ambiguity.connection_id,
                canonical_entity_type=ambiguity.canonical_entity_type,
                canonical_entity_id=target.id,
                external_resource=ambiguity.external_resource,
                external_record_id=ambiguity.external_record_id,
                last_synced_at=utcnow(),
            )
            try:
                with db.begin_nested():
                    db.add(ext_link)
                    db.flush()
            except IntegrityError:
                raise ConflictError("Concurrent external record link creation conflict.")

        latest_ev = (
            db.execute(
                select(SyncEvent)
                .where(
                    SyncEvent.organization_id == ctx.organization_id,
                    SyncEvent.connection_id == ambiguity.connection_id,
                    SyncEvent.external_resource == ambiguity.external_resource,
                    SyncEvent.external_record_id == ambiguity.external_record_id,
                )
                .order_by(SyncEvent.created_at.desc())
                .limit(1)
            )
            .scalars()
            .first()
        )
        raw_in_dt = None
        if latest_ev is not None and isinstance(latest_ev.payload, dict):
            raw_in_dt = latest_ev.payload.get("updated_at") or latest_ev.payload.get("modified")

        _apply_owned_summary_updates(
            db,
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            connection_id=ambiguity.connection_id,
            entity_type=ambiguity.canonical_entity_type,
            entity=target,
            summary=summary,
            incoming_updated_at=raw_in_dt,
        )
        canonical_entity_id = target.id
        ambiguity.status = "linked"
        ambiguity.resolved_canonical_entity_id = target.id
        ambiguity.resolved_by_user_id = ctx.user_id
        ambiguity.resolved_at = utcnow()
        ambiguity.resolution_reason = payload.reason

    elif payload.action == "create_new":
        if existing_link is not None:
            raise ConflictError("External record already has an ExternalRecordLink; cannot create_new.")

        etype = ambiguity.canonical_entity_type
        provenance = {
            "source_connection_id": str(ambiguity.connection_id),
            "external_resource": ambiguity.external_resource,
            "external_record_id": ambiguity.external_record_id,
            "manual_resolution_ambiguity_id": str(ambiguity.id),
            "resolved_by_user_id": str(ctx.user_id),
            "ingested_at": utcnow().isoformat(),
        }

        if etype == "product":
            norm_sku = normalize_code(payload.sku or summary.get("sku"))
            if not norm_sku:
                raise _validation_error("missing_required_sku", "A valid non-empty SKU is required to create a new Product.")
            new_obj: Any = Product(
                organization_id=ctx.organization_id,
                sku=norm_sku,
                name=str(summary.get("name") or norm_sku),
                product_type=summary.get("product_type"),
                uom=summary.get("uom"),
                unit_cost=Decimal("0"),
                currency=str(summary.get("currency") or "USD"),
                status=str(summary.get("status") or "active"),
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
            )
        elif etype == "vendor":
            norm_vcode = normalize_code(payload.vendor_code or summary.get("vendor_code"))
            if not norm_vcode:
                raise _validation_error(
                    "missing_required_vendor_code",
                    "A valid non-empty vendor_code is required to create a new Vendor.",
                )
            new_obj = Vendor(
                organization_id=ctx.organization_id,
                vendor_code=norm_vcode,
                name=str(summary.get("name") or norm_vcode),
                contact_email=normalize_email(summary.get("contact_email")),
                phone=summary.get("phone"),
                currency=summary.get("currency"),
                status=str(summary.get("status") or "active"),
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
            )
        elif etype == "customer":
            name = str(summary.get("name") or "").strip()
            if not name:
                raise _validation_error("missing_required_name", "Customer name is required to create a new Customer.")
            new_obj = Customer(
                organization_id=ctx.organization_id,
                customer_code=normalize_code(summary.get("customer_code")),
                name=name,
                email=normalize_email(summary.get("email")),
                currency=str(summary.get("currency") or "USD"),
                status=str(summary.get("status") or "active"),
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
            )
        elif etype == "contact":
            new_obj = Contact(
                organization_id=ctx.organization_id,
                first_name=summary.get("first_name"),
                last_name=summary.get("last_name"),
                full_name=summary.get("full_name"),
                email=normalize_email(summary.get("email")),
                phone=summary.get("phone"),
                job_title=summary.get("job_title"),
                status=str(summary.get("status") or "active"),
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
            )
        else:
            raise _validation_error("unsupported_create_new", f"create_new is not supported for '{etype}'.")

        try:
            with db.begin_nested():
                db.add(new_obj)
                db.flush()
        except IntegrityError:
            raise ConflictError(f"A canonical {etype} with that unique business identifier already exists; use link_existing.")

        ext_link = ExternalRecordLink(
            organization_id=ctx.organization_id,
            connection_id=ambiguity.connection_id,
            canonical_entity_type=etype,
            canonical_entity_id=new_obj.id,
            external_resource=ambiguity.external_resource,
            external_record_id=ambiguity.external_record_id,
            last_synced_at=utcnow(),
        )
        db.add(ext_link)
        db.flush()

        canonical_entity_id = new_obj.id
        ambiguity.status = "created_new"
        ambiguity.resolved_canonical_entity_id = new_obj.id
        ambiguity.resolved_by_user_id = ctx.user_id
        ambiguity.resolved_at = utcnow()
        ambiguity.resolution_reason = payload.reason

    elif payload.action == "dismiss":
        ambiguity.status = "dismissed"
        ambiguity.resolved_canonical_entity_id = None
        ambiguity.resolved_by_user_id = ctx.user_id
        ambiguity.resolved_at = utcnow()
        ambiguity.resolution_reason = payload.reason

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=ambiguity.connection_id,
        correlation_id=ctx.correlation_id,
        operation=f"identity.ambiguity.resolve.{payload.action}",
        result="success",
        message=f"Resolved identity ambiguity {ambiguity.id} via '{payload.action}'.",
        details={
            "ambiguity_id": str(ambiguity.id),
            "canonical_entity_type": ambiguity.canonical_entity_type,
            "external_resource": ambiguity.external_resource,
            "external_record_id": ambiguity.external_record_id,
            "previous_link_id": str(previous_link_id) if previous_link_id else None,
            "new_link_id": str(ext_link.id) if ext_link else None,
            "canonical_entity_id": str(canonical_entity_id) if canonical_entity_id else None,
            "reason": payload.reason,
            "outcome": ambiguity.status,
        },
    )
    db.commit()
    db.refresh(ambiguity)

    replayed_ids: list[uuid.UUID] = []
    replay_statuses: dict[str, str] = {}
    if payload.action in ("link_existing", "create_new"):
        from app.modules.sync_engine.service import process_sync_event

        pending_events = (
            db.execute(
                select(SyncEvent).where(
                    SyncEvent.organization_id == ctx.organization_id,
                    SyncEvent.connection_id == ambiguity.connection_id,
                    SyncEvent.external_resource == ambiguity.external_resource,
                    SyncEvent.external_record_id == ambiguity.external_record_id,
                    SyncEvent.status == "awaiting_review",
                )
            )
            .scalars()
            .all()
        )
        for ev in pending_events:
            ev.status = "pending"
            ev.replay_count += 1
            ev.last_error_category = None
            ev.last_error_message = None
            db.commit()
            res = process_sync_event(
                db,
                organization_id=ctx.organization_id,
                sync_event_id=ev.id,
                actor_user_id=ctx.user_id,
            )
            replayed_ids.append(ev.id)
            replay_statuses[str(ev.id)] = res.status

    return ResolveAmbiguityResponse(
        ambiguity=_to_ambiguity_response(ambiguity),
        external_link_id=ext_link.id if ext_link else None,
        canonical_entity_id=canonical_entity_id,
        replayed_event_ids=replayed_ids,
        replay_statuses=replay_statuses,
    )


def manual_link_external_record(
    db: Session,
    ctx: TenantContext,
    payload: ManualLinkRequest,
) -> ExternalRecordLinkResponse:
    """Manually associate an external record with an existing canonical entity without silent reassignment."""
    _get_tenant_connection(db, ctx.organization_id, payload.connection_id)
    _get_tenant_canonical_entity(
        db,
        organization_id=ctx.organization_id,
        canonical_entity_type=payload.canonical_entity_type,
        canonical_entity_id=payload.canonical_entity_id,
    )

    existing = db.execute(
        select(ExternalRecordLink).where(
            ExternalRecordLink.organization_id == ctx.organization_id,
            ExternalRecordLink.connection_id == payload.connection_id,
            ExternalRecordLink.external_resource == payload.external_resource,
            ExternalRecordLink.external_record_id == payload.external_record_id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(
            f"ExternalRecordLink already exists for {payload.external_resource}:{payload.external_record_id} "
            f"(linked to {existing.canonical_entity_type}:{existing.canonical_entity_id})."
        )

    link = ExternalRecordLink(
        organization_id=ctx.organization_id,
        connection_id=payload.connection_id,
        canonical_entity_type=payload.canonical_entity_type,
        canonical_entity_id=payload.canonical_entity_id,
        external_resource=payload.external_resource,
        external_record_id=payload.external_record_id,
        last_synced_at=utcnow(),
    )
    try:
        with db.begin_nested():
            db.add(link)
            db.flush()
    except IntegrityError:
        raise ConflictError("ExternalRecordLink already exists for this connection and external record.")

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=payload.connection_id,
        correlation_id=ctx.correlation_id,
        operation="canonical.external_link.linked",
        result="success",
        message=f"Manually linked {payload.external_resource}:{payload.external_record_id} to {payload.canonical_entity_type}:{payload.canonical_entity_id}.",
        details={
            "link_id": str(link.id),
            "canonical_entity_type": payload.canonical_entity_type,
            "canonical_entity_id": str(payload.canonical_entity_id),
            "external_resource": payload.external_resource,
            "external_record_id": payload.external_record_id,
            "previous_link_id": None,
            "new_link_id": str(link.id),
            "reason": payload.reason,
            "outcome": "linked",
        },
    )
    db.commit()
    db.refresh(link)
    return ExternalRecordLinkResponse(
        id=link.id,
        organization_id=link.organization_id,
        connection_id=link.connection_id,
        canonical_entity_type=link.canonical_entity_type,
        canonical_entity_id=link.canonical_entity_id,
        external_resource=link.external_resource,
        external_record_id=link.external_record_id,
        provider_reference=link.provider_reference,
        last_synced_hash=link.last_synced_hash,
        last_synced_at=link.last_synced_at,
    )


def manual_unlink_external_record(
    db: Session,
    ctx: TenantContext,
    link_id: uuid.UUID,
    *,
    reason: str,
) -> UnlinkExternalLinkResponse:
    """Safely delete an ExternalRecordLink while preserving audit history and never deleting the canonical entity."""
    cleaned_reason = reason.strip()
    if len(cleaned_reason) < 3:
        raise _validation_error("invalid_reason", "Unlink reason must contain at least 3 non-whitespace characters.")

    link = db.execute(
        select(ExternalRecordLink).where(
            ExternalRecordLink.id == link_id,
            ExternalRecordLink.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if link is None:
        raise NotFoundError("ExternalRecordLink", link_id)

    resp = UnlinkExternalLinkResponse(
        unlinked_link_id=link.id,
        organization_id=link.organization_id,
        connection_id=link.connection_id,
        canonical_entity_type=link.canonical_entity_type,
        canonical_entity_id=link.canonical_entity_id,
        external_resource=link.external_resource,
        external_record_id=link.external_record_id,
        reason=cleaned_reason,
    )

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=link.connection_id,
        correlation_id=ctx.correlation_id,
        operation="canonical.external_link.unlinked",
        result="success",
        message=f"Unlinked {link.external_resource}:{link.external_record_id} from {link.canonical_entity_type}:{link.canonical_entity_id}.",
        details={
            "previous_link_id": str(link.id),
            "new_link_id": None,
            "canonical_entity_type": link.canonical_entity_type,
            "canonical_entity_id": str(link.canonical_entity_id),
            "external_resource": link.external_resource,
            "external_record_id": link.external_record_id,
            "reason": cleaned_reason,
            "outcome": "unlinked",
        },
    )
    db.delete(link)
    db.commit()
    return resp
