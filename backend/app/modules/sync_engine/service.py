from __future__ import annotations

import hashlib
import hmac
import json
import random
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret_dict, encrypt_secret_dict
from app.core.database import utcnow
from app.core.errors import NotFoundError, RCHError
from app.core.messaging import publish_sync_message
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
    SalesOrder,
    Vendor,
)
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.identity_resolution.service import (
    ResolutionOutcome,
    check_product_compatibility,
    normalize_code,
    queue_identity_ambiguity,
    resolve_contact_identity,
    resolve_customer_identity,
    resolve_product_identity,
    resolve_vendor_identity,
    sanitize_payload_summary,
)
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.integration_engine.schemas import ExecuteRequestInput
from app.modules.integration_engine.service import execute_connection_request
from app.modules.mapping_engine.models import FieldMapping
from app.modules.mapping_engine.service import execute_mapping_rules
from app.modules.ownership.schemas import EvaluateUpdateRequest
from app.modules.ownership.service import evaluate_field_update
from app.modules.sync_engine.models import (
    IdempotencyRecord,
    OutboxEvent,
    SyncCheckpoint,
    SyncEvent,
    SyncRun,
)
from app.modules.sync_engine.schemas import (
    SyncCheckpointResponse,
    SyncEventResponse,
    SyncRunResponse,
    TriggerSyncRequest,
    WebhookIngestResponse,
)

RETRYABLE_ERROR_CATEGORIES = frozenset(
    {"rate_limited", "timeout", "upstream_server_error", "network_error", "transient_error"}
)


def _payload_hash(data: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _run_to_resp(r: SyncRun) -> SyncRunResponse:
    return SyncRunResponse(
        id=r.id,
        organization_id=r.organization_id,
        connection_id=r.connection_id,
        mode=r.mode,
        external_resource=r.external_resource,
        canonical_entity_type=r.canonical_entity_type,
        status=r.status,
        events_enqueued=r.events_enqueued,
        events_deduplicated=r.events_deduplicated,
        events_processed=r.events_processed,
        events_failed=r.events_failed,
        events_dead_lettered=r.events_dead_lettered,
        cursor_before=r.cursor_before,
        cursor_after=r.cursor_after,
        correlation_id=r.correlation_id,
        started_at=r.started_at,
        completed_at=r.completed_at,
        error_message=r.error_message,
    )


def _event_to_resp(e: SyncEvent) -> SyncEventResponse:
    return SyncEventResponse(
        id=e.id,
        organization_id=e.organization_id,
        connection_id=e.connection_id,
        sync_run_id=e.sync_run_id,
        source_mode=e.source_mode,
        dedup_key=e.dedup_key,
        external_resource=e.external_resource,
        canonical_entity_type=e.canonical_entity_type,
        external_record_id=e.external_record_id,
        status=e.status,
        attempt_count=e.attempt_count,
        max_attempts=e.max_attempts,
        replay_count=e.replay_count,
        next_retry_at=e.next_retry_at,
        last_error_category=e.last_error_category,
        last_error_message=e.last_error_message,
        correlation_id=e.correlation_id,
        processed_at=e.processed_at,
        created_at=e.created_at,
    )


def compute_backoff_seconds(
    attempt: int,
    *,
    retry_after_seconds: int | None = None,
    base_seconds: float = 2.0,
    max_seconds: float = 300.0,
) -> float:
    """Exponential backoff with jitter, always honoring provider Retry-After when higher."""
    exp = min(base_seconds * (2 ** max(attempt - 1, 0)), max_seconds)
    jitter = random.uniform(0.0, min(exp * 0.25, 5.0))
    computed = exp + jitter
    if retry_after_seconds is not None and retry_after_seconds > 0:
        return max(computed, float(retry_after_seconds))
    return computed


def configure_webhook_secret(
    db: Session,
    ctx: TenantContext,
    connection_id: uuid.UUID,
    webhook_secret: str,
) -> dict[str, Any]:
    conn = db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.id == connection_id,
            IntegrationConnection.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if conn is None:
        raise NotFoundError("IntegrationConnection", connection_id)

    key_ver, encrypted = encrypt_secret_dict({"webhook_secret": webhook_secret})
    extra = dict(conn.extra_config or {})
    extra["webhook_secret_encrypted"] = encrypted
    extra["webhook_secret_key_version"] = key_ver
    conn.extra_config = extra

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        operation="sync.webhook_secret.configure",
        result="success",
        message="Stored encrypted webhook signing secret.",
    )
    db.commit()
    return {"connection_id": str(conn.id), "webhook_secret_configured": True}


def enqueue_sync_event(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    sync_run_id: uuid.UUID | None,
    source_mode: str,
    external_resource: str,
    canonical_entity_type: str,
    external_record_id: str,
    dedup_key: str,
    payload: dict[str, Any],
    max_attempts: int = 3,
    correlation_id: str | None = None,
) -> tuple[SyncEvent, bool]:
    """Durably persist a SyncEvent + transactional OutboxEvent in the same transaction.

    Returns (sync_event, is_duplicate).
    """
    corr = correlation_id or get_correlation_id()
    existing = db.execute(
        select(SyncEvent).where(
            SyncEvent.organization_id == organization_id,
            SyncEvent.connection_id == connection_id,
            SyncEvent.dedup_key == dedup_key,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing, True

    p_hash = _payload_hash(payload)
    ev = SyncEvent(
        organization_id=organization_id,
        connection_id=connection_id,
        sync_run_id=sync_run_id,
        source_mode=source_mode,
        dedup_key=dedup_key,
        external_resource=external_resource,
        canonical_entity_type=canonical_entity_type,
        external_record_id=external_record_id,
        payload_hash=p_hash,
        payload=payload,
        status="pending",
        attempt_count=0,
        max_attempts=max_attempts,
        correlation_id=corr,
    )
    db.add(ev)
    db.flush()

    outbox = OutboxEvent(
        organization_id=organization_id,
        aggregate_type="sync_event",
        aggregate_id=ev.id,
        event_type="sync.event.enqueued",
        payload={
            "type": "sync.event.process",
            "organization_id": str(organization_id),
            "connection_id": str(connection_id),
            "sync_event_id": str(ev.id),
            "correlation_id": corr,
        },
        correlation_id=corr,
        status="pending",
    )
    db.add(outbox)
    db.flush()
    return ev, False


def dispatch_pending_outbox(db: Session, *, limit: int = 50) -> int:
    """Publish pending OutboxEvent rows to RabbitMQ with tenant headers & correlation IDs."""
    rows = (
        db.execute(
            select(OutboxEvent)
            .where(OutboxEvent.status == "pending")
            .order_by(OutboxEvent.created_at.asc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    published = 0
    for row in rows:
        row.publish_attempts += 1
        try:
            publish_sync_message(
                row.payload,
                correlation_id=row.correlation_id,
                organization_id=str(row.organization_id),
            )
            row.status = "published"
            row.published_at = utcnow()
            row.last_error = None
            published += 1
        except Exception as exc:
            row.last_error = str(exc)
            if row.publish_attempts >= 5:
                row.status = "failed"
    db.commit()
    return published


def _parse_iso_dt(value: Any) -> datetime | None:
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


def _norm_eval_val(val: Any) -> Any:
    if isinstance(val, Decimal):
        return float(val)
    return val


def _apply_owned_fields(
    db: Session,
    *,
    org_id: uuid.UUID,
    entity_type: str,
    obj: Any,
    event: SyncEvent,
    updates: dict[str, Any],
    numeric_fields: frozenset[str] = frozenset(),
) -> bool:
    """Evaluate field-level ownership before mutating an existing canonical entity.

    Returns True if at least one field was updated on `obj`.
    """
    existing_src = _parse_uuid_or_none((getattr(obj, "provenance", None) or {}).get("source_connection_id"))
    existing_dt = getattr(obj, "as_of_timestamp", None) or getattr(obj, "updated_at", None)
    raw_in_dt = (event.payload or {}).get("updated_at") or (event.payload or {}).get("modified")
    incoming_dt = _parse_iso_dt(raw_in_dt)

    any_applied = False
    for field_name, raw_incoming in updates.items():
        if raw_incoming is None:
            continue
        existing_val = getattr(obj, field_name, None)
        eval_existing = _norm_eval_val(existing_val)
        eval_incoming = float(raw_incoming) if field_name in numeric_fields else raw_incoming

        decision = evaluate_field_update(
            db,
            organization_id=org_id,
            actor_user_id=None,
            req=EvaluateUpdateRequest(
                entity_type=entity_type,
                entity_id=str(obj.id),
                field_name=field_name,
                existing_value=eval_existing,
                incoming_value=eval_incoming,
                existing_source_connection_id=existing_src,
                incoming_source_connection_id=event.connection_id,
                existing_updated_at=existing_dt,
                incoming_updated_at=incoming_dt,
                incoming_timestamp_reliable=incoming_dt is not None,
            ),
            commit=False,
        )
        if decision.decision == "apply_incoming":
            new_val = (
                Decimal(str(decision.resulting_value))
                if field_name in numeric_fields and decision.resulting_value is not None
                else decision.resulting_value
            )
            setattr(obj, field_name, new_val)
            any_applied = True
    return any_applied


@dataclass
class _UpsertResult:
    entity_id: uuid.UUID | None
    resolution: ResolutionOutcome | None = None


def _upsert_canonical_from_mapped(
    db: Session,
    *,
    event: SyncEvent,
    canonical_data: dict[str, Any],
    unknown_fields: dict[str, Any],
) -> _UpsertResult:
    """Materialize mapped data into canonical tables with identity resolution, ExternalRecordLink & ownership checks."""
    org_id = event.organization_id
    entity_type = event.canonical_entity_type
    extensions = canonical_data.pop("extensions", {}) or {}
    provenance = {
        "source_connection_id": str(event.connection_id),
        "external_resource": event.external_resource,
        "external_record_id": event.external_record_id,
        "sync_event_id": str(event.id),
        "correlation_id": event.correlation_id,
        "ingested_at": utcnow().isoformat(),
    }

    link = db.execute(
        select(ExternalRecordLink).where(
            ExternalRecordLink.organization_id == org_id,
            ExternalRecordLink.connection_id == event.connection_id,
            ExternalRecordLink.external_resource == event.external_resource,
            ExternalRecordLink.external_record_id == event.external_record_id,
        )
    ).scalar_one_or_none()

    entity_id: uuid.UUID
    if entity_type == "customer":
        res = resolve_customer_identity(
            db,
            organization_id=org_id,
            connection_id=event.connection_id,
            external_resource=event.external_resource,
            external_record_id=event.external_record_id,
            canonical_data=canonical_data,
            extensions=extensions,
            unknown_fields=unknown_fields,
            sync_run_id=event.sync_run_id,
            sync_event_id=event.id,
            correlation_id=event.correlation_id,
        )
        if res.outcome in ("ambiguous", "deferred"):
            return _UpsertResult(entity_id=None, resolution=res)
        if res.external_link is not None:
            link = res.external_link

        obj = db.get(Customer, res.canonical_entity_id) if res.outcome == "matched" and res.canonical_entity_id else None
        if obj is None:
            obj = Customer(
                organization_id=org_id,
                customer_code=res.normalized_identifiers.get("customer_code"),
                name=canonical_data.get("name") or event.external_record_id,
                email=res.normalized_identifiers.get("email"),
                currency=canonical_data.get("currency") or "USD",
                status=canonical_data.get("status") or "active",
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
                extensions=extensions,
                unknown_fields=unknown_fields,
            )
            db.add(obj)
            db.flush()
        else:
            applied = _apply_owned_fields(
                db,
                org_id=org_id,
                entity_type="customer",
                obj=obj,
                event=event,
                updates={
                    "customer_code": res.normalized_identifiers.get("customer_code") or canonical_data.get("customer_code"),
                    "name": canonical_data.get("name"),
                    "email": res.normalized_identifiers.get("email") or canonical_data.get("email"),
                    "currency": canonical_data.get("currency"),
                    "status": canonical_data.get("status"),
                },
            )
            if applied:
                obj.provenance = provenance
                obj.extensions = {**obj.extensions, **extensions}
                obj.unknown_fields = {**obj.unknown_fields, **unknown_fields}
        entity_id = obj.id

    elif entity_type == "contact":
        cust_id: uuid.UUID | None = None
        cust_ext = canonical_data.get("customer_ext_id")
        unresolved: dict[str, Any] = dict(unknown_fields)
        if cust_ext:
            cust_link = db.execute(
                select(ExternalRecordLink).where(
                    ExternalRecordLink.organization_id == org_id,
                    ExternalRecordLink.connection_id == event.connection_id,
                    ExternalRecordLink.canonical_entity_type == "customer",
                    ExternalRecordLink.external_record_id == str(cust_ext),
                )
            ).scalar_one_or_none()
            if cust_link is not None:
                cust_id = cust_link.canonical_entity_id
            else:
                unresolved["unresolved_customer_ext_id"] = str(cust_ext)

        res = resolve_contact_identity(
            db,
            organization_id=org_id,
            connection_id=event.connection_id,
            external_resource=event.external_resource,
            external_record_id=event.external_record_id,
            canonical_data=canonical_data,
            incoming_customer_id=cust_id,
            extensions=extensions,
            unknown_fields=unknown_fields,
            sync_run_id=event.sync_run_id,
            sync_event_id=event.id,
            correlation_id=event.correlation_id,
        )
        if res.outcome in ("ambiguous", "deferred"):
            return _UpsertResult(entity_id=None, resolution=res)
        if res.external_link is not None:
            link = res.external_link

        obj = db.get(Contact, res.canonical_entity_id) if res.outcome == "matched" and res.canonical_entity_id else None
        if obj is None:
            first_n = canonical_data.get("first_name")
            last_n = canonical_data.get("last_name")
            full_n = canonical_data.get("full_name") or (
                " ".join(p for p in (first_n, last_n) if p).strip() or None
            )
            obj = Contact(
                organization_id=org_id,
                customer_id=cust_id,
                first_name=first_n,
                last_name=last_n,
                full_name=full_n,
                email=res.normalized_identifiers.get("email"),
                phone=canonical_data.get("phone"),
                job_title=canonical_data.get("job_title"),
                status=canonical_data.get("status") or "active",
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
                extensions=extensions,
                unknown_fields=unresolved,
            )
            db.add(obj)
            db.flush()
        else:
            applied = _apply_owned_fields(
                db,
                org_id=org_id,
                entity_type="contact",
                obj=obj,
                event=event,
                updates={
                    "first_name": canonical_data.get("first_name"),
                    "last_name": canonical_data.get("last_name"),
                    "full_name": canonical_data.get("full_name"),
                    "email": res.normalized_identifiers.get("email") or canonical_data.get("email"),
                    "phone": canonical_data.get("phone"),
                    "job_title": canonical_data.get("job_title"),
                    "status": canonical_data.get("status"),
                },
            )
            if cust_id is not None and obj.customer_id is None:
                obj.customer_id = cust_id
                applied = True
            if applied:
                obj.provenance = provenance
                obj.extensions = {**obj.extensions, **extensions}
                obj.unknown_fields = {**obj.unknown_fields, **unresolved}
        entity_id = obj.id

    elif entity_type == "product":
        res = resolve_product_identity(
            db,
            organization_id=org_id,
            connection_id=event.connection_id,
            external_resource=event.external_resource,
            external_record_id=event.external_record_id,
            canonical_data=canonical_data,
            extensions=extensions,
            sync_run_id=event.sync_run_id,
            sync_event_id=event.id,
            correlation_id=event.correlation_id,
        )
        if res.outcome in ("ambiguous", "deferred"):
            return _UpsertResult(entity_id=None, resolution=res)
        if res.external_link is not None:
            link = res.external_link

        obj = db.get(Product, res.canonical_entity_id) if res.outcome == "matched" and res.canonical_entity_id else None
        if obj is None:
            norm_sku = res.normalized_identifiers["sku"]
            sales_p = canonical_data.get("sales_price")
            new_prod = Product(
                organization_id=org_id,
                sku=norm_sku,
                name=canonical_data.get("name") or norm_sku,
                description=canonical_data.get("description"),
                product_type=canonical_data.get("product_type"),
                uom=canonical_data.get("uom"),
                unit_cost=Decimal(str(canonical_data.get("unit_cost", 0))),
                sales_price=Decimal(str(sales_p)) if sales_p is not None else None,
                currency=canonical_data.get("currency") or "USD",
                status=canonical_data.get("status") or "active",
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
                extensions=extensions,
                unknown_fields=unknown_fields,
            )
            try:
                with db.begin_nested():
                    db.add(new_prod)
                    db.flush()
                obj = new_prod
            except IntegrityError:
                obj = db.execute(
                    select(Product).where(
                        Product.organization_id == org_id,
                        func.upper(func.trim(Product.sku)) == norm_sku,
                    )
                ).scalar_one_or_none()
                if obj is None:
                    raise
                ok, compat_reason = check_product_compatibility(
                    candidate=obj, canonical_data=canonical_data, extensions=extensions
                )
                if not ok:
                    summary = sanitize_payload_summary(
                        canonical_entity_type="product", canonical_data=canonical_data, extensions=extensions
                    )
                    amb = queue_identity_ambiguity(
                        db,
                        organization_id=org_id,
                        connection_id=event.connection_id,
                        canonical_entity_type="product",
                        external_resource=event.external_resource,
                        external_record_id=event.external_record_id,
                        candidate_entity_ids=[obj.id],
                        incoming_payload_summary={**summary, "incompatibility": compat_reason},
                        match_reason="ambiguous_sku_match",
                        sync_run_id=event.sync_run_id,
                        sync_event_id=event.id,
                        correlation_id=event.correlation_id,
                    )
                    return _UpsertResult(
                        entity_id=None,
                        resolution=ResolutionOutcome(
                            outcome="ambiguous",
                            ambiguity_id=amb.id,
                            match_reason="ambiguous_sku_match",
                            candidate_entity_ids=[obj.id],
                        ),
                    )
                applied = _apply_owned_fields(
                    db,
                    org_id=org_id,
                    entity_type="product",
                    obj=obj,
                    event=event,
                    updates={
                        "name": canonical_data.get("name"),
                        "description": canonical_data.get("description"),
                        "product_type": canonical_data.get("product_type"),
                        "uom": canonical_data.get("uom"),
                        "unit_cost": canonical_data.get("unit_cost"),
                        "sales_price": canonical_data.get("sales_price"),
                        "currency": canonical_data.get("currency"),
                        "status": canonical_data.get("status"),
                    },
                    numeric_fields=frozenset({"unit_cost", "sales_price"}),
                )
                if applied:
                    obj.provenance = provenance
        else:
            applied = _apply_owned_fields(
                db,
                org_id=org_id,
                entity_type="product",
                obj=obj,
                event=event,
                updates={
                    "name": canonical_data.get("name"),
                    "description": canonical_data.get("description"),
                    "product_type": canonical_data.get("product_type"),
                    "uom": canonical_data.get("uom"),
                    "unit_cost": canonical_data.get("unit_cost"),
                    "sales_price": canonical_data.get("sales_price"),
                    "currency": canonical_data.get("currency"),
                    "status": canonical_data.get("status"),
                },
                numeric_fields=frozenset({"unit_cost", "sales_price"}),
            )
            if applied:
                obj.provenance = provenance
        entity_id = obj.id

    elif entity_type == "inventory_balance":
        prod_ext = canonical_data.get("product_ext_id")
        raw_sku = canonical_data.get("sku")
        loc_code = str(canonical_data.get("location_code") or "DEFAULT")

        prod: Product | None = None
        if prod_ext:
            prod_link = db.execute(
                select(ExternalRecordLink).where(
                    ExternalRecordLink.organization_id == org_id,
                    ExternalRecordLink.connection_id == event.connection_id,
                    ExternalRecordLink.canonical_entity_type == "product",
                    ExternalRecordLink.external_record_id == str(prod_ext),
                )
            ).scalar_one_or_none()
            if prod_link is not None:
                prod = db.get(Product, prod_link.canonical_entity_id)

        if prod is None:
            sku_candidate = normalize_code(raw_sku or prod_ext)
            if not sku_candidate:
                summary = sanitize_payload_summary(
                    canonical_entity_type="inventory_balance",
                    canonical_data=canonical_data,
                    extensions=extensions,
                )
                amb = queue_identity_ambiguity(
                    db,
                    organization_id=org_id,
                    connection_id=event.connection_id,
                    canonical_entity_type="inventory_balance",
                    external_resource=event.external_resource,
                    external_record_id=event.external_record_id,
                    candidate_entity_ids=[],
                    incoming_payload_summary=summary,
                    match_reason="manual_review_required",
                    sync_run_id=event.sync_run_id,
                    sync_event_id=event.id,
                    correlation_id=event.correlation_id,
                )
                return _UpsertResult(
                    entity_id=None,
                    resolution=ResolutionOutcome(
                        outcome="deferred",
                        ambiguity_id=amb.id,
                        match_reason="manual_review_required",
                    ),
                )
            prod = db.execute(
                select(Product).where(
                    Product.organization_id == org_id,
                    func.upper(func.trim(Product.sku)) == sku_candidate,
                )
            ).scalar_one_or_none()
            if prod is None:
                new_prod = Product(
                    organization_id=org_id,
                    sku=sku_candidate,
                    name=sku_candidate,
                    schema_version=CANONICAL_SCHEMA_VERSION,
                    provenance=provenance,
                )
                try:
                    with db.begin_nested():
                        db.add(new_prod)
                        db.flush()
                    prod = new_prod
                except IntegrityError:
                    prod = db.execute(
                        select(Product).where(
                            Product.organization_id == org_id,
                            func.upper(func.trim(Product.sku)) == sku_candidate,
                        )
                    ).scalar_one_or_none()
                    if prod is None:
                        raise

        loc = db.execute(
            select(InventoryLocation).where(
                InventoryLocation.organization_id == org_id, InventoryLocation.code == loc_code
            )
        ).scalar_one_or_none()
        if loc is None:
            loc = InventoryLocation(
                organization_id=org_id,
                code=loc_code,
                name=loc_code,
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
            )
            db.add(loc)
            db.flush()

        bal = db.execute(
            select(InventoryBalance).where(
                InventoryBalance.organization_id == org_id,
                InventoryBalance.product_id == prod.id,
                InventoryBalance.location_id == loc.id,
            )
        ).scalar_one_or_none()
        on_hand = Decimal(str(canonical_data.get("on_hand_qty", 0)))
        reserved = Decimal(str(canonical_data.get("reserved_qty", 0)))
        avail = Decimal(str(canonical_data.get("available_qty", on_hand - reserved)))
        if bal is None:
            bal = InventoryBalance(
                organization_id=org_id,
                product_id=prod.id,
                location_id=loc.id,
                on_hand_qty=on_hand,
                reserved_qty=reserved,
                available_qty=avail,
                uom=canonical_data.get("uom"),
                as_of_timestamp=utcnow(),
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
                extensions=extensions,
                unknown_fields=unknown_fields,
            )
            db.add(bal)
            db.flush()
        else:
            applied = _apply_owned_fields(
                db,
                org_id=org_id,
                entity_type="inventory_balance",
                obj=bal,
                event=event,
                updates={
                    "on_hand_qty": on_hand,
                    "reserved_qty": reserved,
                    "available_qty": avail,
                    "uom": canonical_data.get("uom"),
                },
                numeric_fields=frozenset({"on_hand_qty", "reserved_qty", "available_qty"}),
            )
            if applied:
                bal.as_of_timestamp = utcnow()
                bal.provenance = provenance
        entity_id = bal.id

    elif entity_type == "inventory_location":
        loc_code = str(canonical_data.get("code") or event.external_record_id)
        loc = db.execute(
            select(InventoryLocation).where(
                InventoryLocation.organization_id == org_id, InventoryLocation.code == loc_code
            )
        ).scalar_one_or_none()
        if loc is None:
            loc = InventoryLocation(
                organization_id=org_id,
                code=loc_code,
                name=str(canonical_data.get("name") or loc_code),
                location_type=str(canonical_data.get("location_type") or "warehouse"),
                warehouse_code=canonical_data.get("warehouse_code"),
                company_code=canonical_data.get("company_code"),
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
                extensions=extensions,
                unknown_fields=unknown_fields,
            )
            db.add(loc)
            db.flush()
        else:
            applied = _apply_owned_fields(
                db,
                org_id=org_id,
                entity_type="inventory_location",
                obj=loc,
                event=event,
                updates={
                    "name": canonical_data.get("name"),
                    "location_type": canonical_data.get("location_type"),
                    "warehouse_code": canonical_data.get("warehouse_code"),
                    "company_code": canonical_data.get("company_code"),
                },
            )
            if applied:
                loc.provenance = provenance
        entity_id = loc.id

    elif entity_type == "sales_order":
        order_num = str(canonical_data.get("order_number") or event.external_record_id)
        order = db.execute(
            select(SalesOrder).where(
                SalesOrder.organization_id == org_id, SalesOrder.order_number == order_num
            )
        ).scalar_one_or_none()
        if order is None:
            order = SalesOrder(
                organization_id=org_id,
                order_number=order_num,
                status=str(canonical_data.get("status") or "confirmed"),
                total_amount=Decimal(str(canonical_data.get("total_amount", 0))),
                currency=str(canonical_data.get("currency") or "USD"),
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
                extensions=extensions,
                unknown_fields=unknown_fields,
            )
            db.add(order)
            db.flush()
        else:
            applied = _apply_owned_fields(
                db,
                org_id=org_id,
                entity_type="sales_order",
                obj=order,
                event=event,
                updates={
                    "status": canonical_data.get("status"),
                    "total_amount": canonical_data.get("total_amount"),
                    "currency": canonical_data.get("currency"),
                },
                numeric_fields=frozenset({"total_amount"}),
            )
            if applied:
                order.provenance = provenance
        entity_id = order.id

    elif entity_type == "vendor":
        res = resolve_vendor_identity(
            db,
            organization_id=org_id,
            connection_id=event.connection_id,
            external_resource=event.external_resource,
            external_record_id=event.external_record_id,
            canonical_data=canonical_data,
            extensions=extensions,
            unknown_fields=unknown_fields,
            sync_run_id=event.sync_run_id,
            sync_event_id=event.id,
            correlation_id=event.correlation_id,
        )
        if res.outcome in ("ambiguous", "deferred"):
            return _UpsertResult(entity_id=None, resolution=res)
        if res.external_link is not None:
            link = res.external_link

        v = db.get(Vendor, res.canonical_entity_id) if res.outcome == "matched" and res.canonical_entity_id else None
        if v is None:
            norm_vcode = res.normalized_identifiers["vendor_code"]
            new_vendor = Vendor(
                organization_id=org_id,
                vendor_code=norm_vcode,
                name=str(canonical_data.get("name") or norm_vcode),
                contact_email=canonical_data.get("contact_email"),
                phone=canonical_data.get("phone"),
                address=canonical_data.get("address"),
                currency=canonical_data.get("currency"),
                payment_terms=canonical_data.get("payment_terms"),
                status=str(canonical_data.get("status") or "active"),
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
                extensions=extensions,
                unknown_fields=unknown_fields,
            )
            try:
                with db.begin_nested():
                    db.add(new_vendor)
                    db.flush()
                v = new_vendor
            except IntegrityError:
                v = db.execute(
                    select(Vendor).where(
                        Vendor.organization_id == org_id,
                        func.upper(func.trim(Vendor.vendor_code)) == norm_vcode,
                    )
                ).scalar_one_or_none()
                if v is None:
                    raise
                applied = _apply_owned_fields(
                    db,
                    org_id=org_id,
                    entity_type="vendor",
                    obj=v,
                    event=event,
                    updates={
                        "name": canonical_data.get("name"),
                        "contact_email": canonical_data.get("contact_email"),
                        "phone": canonical_data.get("phone"),
                        "address": canonical_data.get("address"),
                        "currency": canonical_data.get("currency"),
                        "payment_terms": canonical_data.get("payment_terms"),
                        "status": canonical_data.get("status"),
                    },
                )
                if applied:
                    v.provenance = provenance
        else:
            applied = _apply_owned_fields(
                db,
                org_id=org_id,
                entity_type="vendor",
                obj=v,
                event=event,
                updates={
                    "name": canonical_data.get("name"),
                    "contact_email": canonical_data.get("contact_email"),
                    "phone": canonical_data.get("phone"),
                    "address": canonical_data.get("address"),
                    "currency": canonical_data.get("currency"),
                    "payment_terms": canonical_data.get("payment_terms"),
                    "status": canonical_data.get("status"),
                },
            )
            if applied:
                v.provenance = provenance
        entity_id = v.id

    elif entity_type == "purchase_order_reference":
        po_num = str(canonical_data.get("po_number") or event.external_record_id)
        unresolved_po: dict[str, Any] = dict(unknown_fields)
        vendor_id: uuid.UUID | None = None
        v_ext = canonical_data.get("vendor_ext_id")
        if v_ext:
            v_link = db.execute(
                select(ExternalRecordLink).where(
                    ExternalRecordLink.organization_id == org_id,
                    ExternalRecordLink.connection_id == event.connection_id,
                    ExternalRecordLink.canonical_entity_type == "vendor",
                    ExternalRecordLink.external_record_id == str(v_ext),
                )
            ).scalar_one_or_none()
            if v_link is not None:
                vendor_id = v_link.canonical_entity_id
            else:
                v_match = db.execute(
                    select(Vendor).where(Vendor.organization_id == org_id, Vendor.vendor_code == str(v_ext))
                ).scalar_one_or_none()
                if v_match is not None:
                    vendor_id = v_match.id
                else:
                    unresolved_po["unresolved_vendor_ext_id"] = str(v_ext)

        po = db.execute(
            select(PurchaseOrderReference).where(
                PurchaseOrderReference.organization_id == org_id,
                PurchaseOrderReference.po_number == po_num,
            )
        ).scalar_one_or_none()
        exp_del = _parse_iso_dt(canonical_data.get("expected_delivery_at"))
        tot_amt = canonical_data.get("total_amount")
        if po is None:
            po = PurchaseOrderReference(
                organization_id=org_id,
                vendor_id=vendor_id,
                po_number=po_num,
                external_po_id=canonical_data.get("external_po_id") or event.external_record_id,
                status=str(canonical_data.get("status") or "submitted"),
                currency=canonical_data.get("currency"),
                total_amount=Decimal(str(tot_amt)) if tot_amt is not None else None,
                approval_status=canonical_data.get("approval_status"),
                expected_delivery_at=exp_del,
                company_code=canonical_data.get("company_code"),
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
                extensions=extensions,
                unknown_fields=unresolved_po,
            )
            db.add(po)
            db.flush()
        else:
            applied = _apply_owned_fields(
                db,
                org_id=org_id,
                entity_type="purchase_order_reference",
                obj=po,
                event=event,
                updates={
                    "external_po_id": canonical_data.get("external_po_id"),
                    "status": canonical_data.get("status"),
                    "currency": canonical_data.get("currency"),
                    "total_amount": tot_amt,
                    "approval_status": canonical_data.get("approval_status"),
                    "company_code": canonical_data.get("company_code"),
                },
                numeric_fields=frozenset({"total_amount"}),
            )
            if vendor_id is not None and po.vendor_id is None:
                po.vendor_id = vendor_id
                applied = True
            if applied:
                po.provenance = provenance
                po.unknown_fields = {**po.unknown_fields, **unresolved_po}
        entity_id = po.id

    elif entity_type == "purchase_order_line":
        po_id: uuid.UUID | None = None
        po_ext = canonical_data.get("purchase_order_ext_id")
        po_num = canonical_data.get("po_number")
        if po_ext:
            po_link = db.execute(
                select(ExternalRecordLink).where(
                    ExternalRecordLink.organization_id == org_id,
                    ExternalRecordLink.connection_id == event.connection_id,
                    ExternalRecordLink.canonical_entity_type == "purchase_order_reference",
                    ExternalRecordLink.external_record_id == str(po_ext),
                )
            ).scalar_one_or_none()
            if po_link is not None:
                po_id = po_link.canonical_entity_id
        if po_id is None and po_num:
            po_row = db.execute(
                select(PurchaseOrderReference).where(
                    PurchaseOrderReference.organization_id == org_id,
                    PurchaseOrderReference.po_number == str(po_num),
                )
            ).scalar_one_or_none()
            if po_row is not None:
                po_id = po_row.id
        if po_id is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="unresolved_parent_purchase_order",
                message="Cannot materialize purchase_order_line: parent PurchaseOrderReference could not be resolved.",
            )

        unresolved_pol: dict[str, Any] = dict(unknown_fields)
        prod_id: uuid.UUID | None = None
        sku = canonical_data.get("sku")
        if sku:
            prod = db.execute(
                select(Product).where(Product.organization_id == org_id, Product.sku == str(sku))
            ).scalar_one_or_none()
            if prod is not None:
                prod_id = prod.id
            else:
                unresolved_pol["unresolved_product_sku"] = str(sku)

        qty = Decimal(str(canonical_data.get("quantity", 0)))
        u_price = Decimal(str(canonical_data.get("unit_price", 0)))
        l_total = (
            Decimal(str(canonical_data["line_total"]))
            if canonical_data.get("line_total") is not None
            else qty * u_price
        )
        pol = db.get(PurchaseOrderLine, link.canonical_entity_id) if link else None
        if pol is None:
            pol = PurchaseOrderLine(
                organization_id=org_id,
                purchase_order_id=po_id,
                product_id=prod_id,
                sku=str(sku) if sku else None,
                description=canonical_data.get("description"),
                quantity=qty,
                uom=canonical_data.get("uom"),
                unit_price=u_price,
                line_total=l_total,
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
                extensions=extensions,
                unknown_fields=unresolved_pol,
            )
            db.add(pol)
            db.flush()
        else:
            applied = _apply_owned_fields(
                db,
                org_id=org_id,
                entity_type="purchase_order_line",
                obj=pol,
                event=event,
                updates={
                    "description": canonical_data.get("description"),
                    "quantity": qty,
                    "uom": canonical_data.get("uom"),
                    "unit_price": u_price,
                    "line_total": l_total,
                },
                numeric_fields=frozenset({"quantity", "unit_price", "line_total"}),
            )
            if applied:
                pol.provenance = provenance
        entity_id = pol.id

    elif entity_type == "goods_receipt":
        rec_num = str(canonical_data.get("receipt_number") or event.external_record_id)
        unresolved_gr: dict[str, Any] = dict(unknown_fields)
        po_ref_id: uuid.UUID | None = None
        po_ext = canonical_data.get("purchase_order_ext_id")
        po_num = canonical_data.get("po_number")
        if po_ext:
            po_link = db.execute(
                select(ExternalRecordLink).where(
                    ExternalRecordLink.organization_id == org_id,
                    ExternalRecordLink.connection_id == event.connection_id,
                    ExternalRecordLink.canonical_entity_type == "purchase_order_reference",
                    ExternalRecordLink.external_record_id == str(po_ext),
                )
            ).scalar_one_or_none()
            if po_link is not None:
                po_ref_id = po_link.canonical_entity_id
            else:
                unresolved_gr["unresolved_purchase_order_ext_id"] = str(po_ext)
        if po_ref_id is None and po_num:
            po_row = db.execute(
                select(PurchaseOrderReference).where(
                    PurchaseOrderReference.organization_id == org_id,
                    PurchaseOrderReference.po_number == str(po_num),
                )
            ).scalar_one_or_none()
            if po_row is not None:
                po_ref_id = po_row.id
            else:
                unresolved_gr["unresolved_po_number"] = str(po_num)

        loc_id: uuid.UUID | None = None
        loc_code = canonical_data.get("location_code")
        if loc_code:
            loc_row = db.execute(
                select(InventoryLocation).where(
                    InventoryLocation.organization_id == org_id,
                    InventoryLocation.code == str(loc_code),
                )
            ).scalar_one_or_none()
            if loc_row is not None:
                loc_id = loc_row.id
            else:
                unresolved_gr["unresolved_location_code"] = str(loc_code)

        rec_dt = _parse_iso_dt(canonical_data.get("received_at")) or utcnow()
        gr = db.execute(
            select(GoodsReceipt).where(
                GoodsReceipt.organization_id == org_id,
                GoodsReceipt.receipt_number == rec_num,
            )
        ).scalar_one_or_none()
        if gr is None:
            gr = GoodsReceipt(
                organization_id=org_id,
                purchase_order_reference_id=po_ref_id,
                location_id=loc_id,
                receipt_number=rec_num,
                external_receipt_id=canonical_data.get("external_receipt_id") or event.external_record_id,
                status=str(canonical_data.get("status") or "received"),
                received_at=rec_dt,
                company_code=canonical_data.get("company_code"),
                notes=canonical_data.get("notes"),
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
                extensions=extensions,
                unknown_fields=unresolved_gr,
            )
            db.add(gr)
            db.flush()
        else:
            applied = _apply_owned_fields(
                db,
                org_id=org_id,
                entity_type="goods_receipt",
                obj=gr,
                event=event,
                updates={
                    "status": canonical_data.get("status"),
                    "company_code": canonical_data.get("company_code"),
                    "notes": canonical_data.get("notes"),
                },
            )
            if po_ref_id is not None and gr.purchase_order_reference_id is None:
                gr.purchase_order_reference_id = po_ref_id
                applied = True
            if loc_id is not None and gr.location_id is None:
                gr.location_id = loc_id
                applied = True
            if applied:
                gr.provenance = provenance
                gr.unknown_fields = {**gr.unknown_fields, **unresolved_gr}
        entity_id = gr.id

    elif entity_type == "goods_receipt_line":
        gr_id: uuid.UUID | None = None
        gr_ext = canonical_data.get("goods_receipt_ext_id")
        rec_num = canonical_data.get("receipt_number")
        if gr_ext:
            gr_link = db.execute(
                select(ExternalRecordLink).where(
                    ExternalRecordLink.organization_id == org_id,
                    ExternalRecordLink.connection_id == event.connection_id,
                    ExternalRecordLink.canonical_entity_type == "goods_receipt",
                    ExternalRecordLink.external_record_id == str(gr_ext),
                )
            ).scalar_one_or_none()
            if gr_link is not None:
                gr_id = gr_link.canonical_entity_id
        if gr_id is None and rec_num:
            gr_row = db.execute(
                select(GoodsReceipt).where(
                    GoodsReceipt.organization_id == org_id,
                    GoodsReceipt.receipt_number == str(rec_num),
                )
            ).scalar_one_or_none()
            if gr_row is not None:
                gr_id = gr_row.id
        if gr_id is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="unresolved_parent_goods_receipt",
                message="Cannot materialize goods_receipt_line: parent GoodsReceipt could not be resolved.",
            )

        unresolved_grl: dict[str, Any] = dict(unknown_fields)
        pol_id: uuid.UUID | None = None
        pol_ext = canonical_data.get("purchase_order_line_ext_id")
        if pol_ext:
            pol_link = db.execute(
                select(ExternalRecordLink).where(
                    ExternalRecordLink.organization_id == org_id,
                    ExternalRecordLink.connection_id == event.connection_id,
                    ExternalRecordLink.canonical_entity_type == "purchase_order_line",
                    ExternalRecordLink.external_record_id == str(pol_ext),
                )
            ).scalar_one_or_none()
            if pol_link is not None:
                pol_id = pol_link.canonical_entity_id
            else:
                unresolved_grl["unresolved_purchase_order_line_ext_id"] = str(pol_ext)

        prod_id = None
        sku = canonical_data.get("sku")
        if sku:
            prod = db.execute(
                select(Product).where(Product.organization_id == org_id, Product.sku == str(sku))
            ).scalar_one_or_none()
            if prod is not None:
                prod_id = prod.id
            else:
                unresolved_grl["unresolved_product_sku"] = str(sku)

        rec_qty = Decimal(str(canonical_data.get("received_quantity", 0)))
        acc_qty = (
            Decimal(str(canonical_data["accepted_quantity"]))
            if canonical_data.get("accepted_quantity") is not None
            else None
        )
        rej_qty = (
            Decimal(str(canonical_data["rejected_quantity"]))
            if canonical_data.get("rejected_quantity") is not None
            else None
        )
        grl = db.get(GoodsReceiptLine, link.canonical_entity_id) if link else None
        if grl is None:
            grl = GoodsReceiptLine(
                organization_id=org_id,
                goods_receipt_id=gr_id,
                purchase_order_line_id=pol_id,
                product_id=prod_id,
                sku=str(sku) if sku else None,
                received_quantity=rec_qty,
                accepted_quantity=acc_qty,
                rejected_quantity=rej_qty,
                uom=canonical_data.get("uom"),
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
                extensions=extensions,
                unknown_fields=unresolved_grl,
            )
            db.add(grl)
            db.flush()
        else:
            applied = _apply_owned_fields(
                db,
                org_id=org_id,
                entity_type="goods_receipt_line",
                obj=grl,
                event=event,
                updates={
                    "received_quantity": rec_qty,
                    "accepted_quantity": acc_qty,
                    "rejected_quantity": rej_qty,
                    "uom": canonical_data.get("uom"),
                },
                numeric_fields=frozenset({"received_quantity", "accepted_quantity", "rejected_quantity"}),
            )
            if applied:
                grl.provenance = provenance
        entity_id = grl.id
    else:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="unsupported_sync_entity_type",
            message=f"Canonical sync materialization is not supported for '{entity_type}'.",
        )

    if link is None:
        new_link = ExternalRecordLink(
            organization_id=org_id,
            connection_id=event.connection_id,
            canonical_entity_type=entity_type,
            canonical_entity_id=entity_id,
            external_resource=event.external_resource,
            external_record_id=event.external_record_id,
            last_synced_hash=event.payload_hash,
            last_synced_at=utcnow(),
        )
        try:
            with db.begin_nested():
                db.add(new_link)
                db.flush()
        except IntegrityError:
            existing_link = db.execute(
                select(ExternalRecordLink).where(
                    ExternalRecordLink.organization_id == org_id,
                    ExternalRecordLink.connection_id == event.connection_id,
                    ExternalRecordLink.external_resource == event.external_resource,
                    ExternalRecordLink.external_record_id == event.external_record_id,
                )
            ).scalar_one_or_none()
            if existing_link is None:
                raise
            existing_link.canonical_entity_id = entity_id
            existing_link.last_synced_hash = event.payload_hash
            existing_link.last_synced_at = utcnow()
    else:
        link.canonical_entity_id = entity_id
        link.last_synced_hash = event.payload_hash
        link.last_synced_at = utcnow()
    db.flush()
    return _UpsertResult(entity_id=entity_id)


def process_sync_event(
    db: Session,
    *,
    organization_id: uuid.UUID,
    sync_event_id: uuid.UUID,
    actor_user_id: uuid.UUID | None = None,
    simulate_retryable_error: str | None = None,
    retry_after_seconds: int | None = None,
) -> SyncEventResponse:
    """Unified idempotent event processor with loop prevention, backoff/Retry-After, and DLQ."""
    event = db.execute(
        select(SyncEvent).where(
            SyncEvent.id == sync_event_id,
            SyncEvent.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    if event is None:
        raise NotFoundError("SyncEvent", sync_event_id)

    if event.status in ("processed", "loop_prevented", "awaiting_review"):
        return _event_to_resp(event)

    # 1. Sync loop prevention (echo marker or identical hash already synced)
    if event.payload.get("_rch_origin") is True:
        event.status = "loop_prevented"
        event.processed_at = utcnow()
        record_audit_event(
            db,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            connection_id=event.connection_id,
            sync_run_id=event.sync_run_id,
            event_id=event.id,
            correlation_id=event.correlation_id,
            operation="sync.event.loop_prevented",
            result="success",
            message="Skipped self-originated sync event to prevent sync loop.",
        )
        db.commit()
        return _event_to_resp(event)

    existing_link = db.execute(
        select(ExternalRecordLink).where(
            ExternalRecordLink.organization_id == organization_id,
            ExternalRecordLink.connection_id == event.connection_id,
            ExternalRecordLink.external_resource == event.external_resource,
            ExternalRecordLink.external_record_id == event.external_record_id,
        )
    ).scalar_one_or_none()
    if existing_link is not None and existing_link.last_synced_hash == event.payload_hash:
        event.status = "loop_prevented"
        event.processed_at = utcnow()
        record_audit_event(
            db,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            connection_id=event.connection_id,
            sync_run_id=event.sync_run_id,
            event_id=event.id,
            correlation_id=event.correlation_id,
            operation="sync.event.loop_prevented",
            result="success",
            message="Payload hash identical to last synced state; skipped echo update.",
        )
        db.commit()
        return _event_to_resp(event)

    event.status = "processing"
    event.attempt_count += 1
    db.flush()

    try:
        if simulate_retryable_error:
            raise RCHError(
                status_code=429 if simulate_retryable_error == "rate_limited" else 503,
                error_category=simulate_retryable_error,
                code=f"simulated_{simulate_retryable_error}",
                message=f"Simulated retryable error ({simulate_retryable_error}).",
                details={"retry_after": retry_after_seconds},
            )

        # Look up active field mapping if configured; otherwise map matching keys safely
        mapping = db.execute(
            select(FieldMapping).where(
                FieldMapping.organization_id == organization_id,
                FieldMapping.connection_id == event.connection_id,
                FieldMapping.external_resource == event.external_resource,
                FieldMapping.canonical_entity_type == event.canonical_entity_type,
                FieldMapping.status == "active",
            )
        ).scalar_one_or_none()

        if mapping is not None:
            mapped = execute_mapping_rules(event.canonical_entity_type, mapping.rules, event.payload)
            if not mapped.valid:
                raise RCHError(
                    status_code=422,
                    error_category="validation_error",
                    code="sync_mapping_validation_failed",
                    message="; ".join(mapped.errors),
                )
            canonical_data = mapped.canonical_output
            unknown_fields = mapped.unknown_fields
        else:
            canonical_data = dict(event.payload)
            unknown_fields = {}

        # Idempotency check before canonical write
        idem_scope = f"sync:{event.connection_id}:{event.external_resource}"
        idem_key = f"{event.dedup_key}:replay:{event.replay_count}"
        existing_idem = db.execute(
            select(IdempotencyRecord).where(
                IdempotencyRecord.organization_id == organization_id,
                IdempotencyRecord.scope == idem_scope,
                IdempotencyRecord.idempotency_key == idem_key,
            )
        ).scalar_one_or_none()

        upsert_res: _UpsertResult | None = None
        if existing_idem is None:
            with db.begin_nested():
                upsert_res = _upsert_canonical_from_mapped(
                    db,
                    event=event,
                    canonical_data=canonical_data,
                    unknown_fields=unknown_fields,
                )
                if upsert_res.entity_id is not None:
                    db.add(
                        IdempotencyRecord(
                            organization_id=organization_id,
                            scope=idem_scope,
                            idempotency_key=idem_key,
                            status="completed",
                            request_hash=event.payload_hash,
                            response_payload={"canonical_entity_id": str(upsert_res.entity_id)},
                        )
                    )
                else:
                    res_meta = upsert_res.resolution
                    db.add(
                        IdempotencyRecord(
                            organization_id=organization_id,
                            scope=idem_scope,
                            idempotency_key=idem_key,
                            status="awaiting_review",
                            request_hash=event.payload_hash,
                            response_payload={
                                "status": "awaiting_review",
                                "outcome": res_meta.outcome if res_meta else "deferred",
                                "ambiguity_id": str(res_meta.ambiguity_id) if res_meta and res_meta.ambiguity_id else None,
                            },
                        )
                    )

        if upsert_res is not None and upsert_res.entity_id is None:
            res_meta = upsert_res.resolution
            event.status = "awaiting_review"
            event.processed_at = None
            event.next_retry_at = None
            event.last_error_category = "identity_ambiguity"
            event.last_error_message = (
                f"Identity resolution {res_meta.outcome}: {res_meta.match_reason}"
                if res_meta
                else "Identity resolution deferred for manual review."
            )
            record_audit_event(
                db,
                organization_id=organization_id,
                actor_user_id=actor_user_id,
                connection_id=event.connection_id,
                sync_run_id=event.sync_run_id,
                event_id=event.id,
                correlation_id=event.correlation_id,
                operation="sync.event.awaiting_review",
                result="deferred",
                message=f"Sync event deferred for manual identity review ({event.external_resource}:{event.external_record_id}).",
                details={
                    "outcome": res_meta.outcome if res_meta else "deferred",
                    "match_reason": res_meta.match_reason if res_meta else None,
                    "ambiguity_id": str(res_meta.ambiguity_id) if res_meta and res_meta.ambiguity_id else None,
                },
            )
            db.commit()
            db.refresh(event)
            return _event_to_resp(event)

        event.status = "processed"
        event.processed_at = utcnow()
        event.next_retry_at = None
        event.last_error_category = None
        event.last_error_message = None

        record_audit_event(
            db,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            connection_id=event.connection_id,
            sync_run_id=event.sync_run_id,
            event_id=event.id,
            correlation_id=event.correlation_id,
            operation="sync.event.process",
            result="success",
            message=f"Processed sync event for {event.external_resource}:{event.external_record_id}.",
            details={"attempt": event.attempt_count, "source_mode": event.source_mode},
        )
        db.commit()
        db.refresh(event)
        return _event_to_resp(event)

    except Exception as exc:
        err_cat = exc.error_category if isinstance(exc, RCHError) else "processing_error"
        err_msg = exc.message if isinstance(exc, RCHError) else str(exc)
        ra_val = None
        if isinstance(exc, RCHError) and exc.details.get("retry_after") is not None:
            try:
                ra_val = int(exc.details["retry_after"])
            except Exception:
                ra_val = None

        retryable = err_cat in RETRYABLE_ERROR_CATEGORIES and event.attempt_count < event.max_attempts
        event.last_error_category = err_cat
        event.last_error_message = err_msg

        if retryable:
            backoff = compute_backoff_seconds(event.attempt_count, retry_after_seconds=ra_val)
            event.status = "retrying"
            event.next_retry_at = utcnow() + timedelta(seconds=backoff)
        else:
            event.status = "dead_lettered"
            event.next_retry_at = None

        record_audit_event(
            db,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            connection_id=event.connection_id,
            sync_run_id=event.sync_run_id,
            event_id=event.id,
            correlation_id=event.correlation_id,
            operation="sync.event.process",
            result="failure",
            error_category=err_cat,
            message=f"Sync event transitioned to '{event.status}': {err_msg}",
            details={
                "attempt": event.attempt_count,
                "max_attempts": event.max_attempts,
                "next_retry_at": event.next_retry_at.isoformat() if event.next_retry_at else None,
            },
        )
        db.commit()
        db.refresh(event)
        return _event_to_resp(event)


def ingest_webhook(
    db: Session,
    *,
    connection_id: uuid.UUID,
    raw_body: bytes,
    headers: dict[str, str],
) -> WebhookIngestResponse:
    """Verify webhook signature (when manifest declares support) and converge onto SyncEvent pipeline."""
    conn = db.get(IntegrationConnection, connection_id)
    if conn is None:
        raise NotFoundError("IntegrationConnection", connection_id)
    manifest = db.get(ConnectorManifest, conn.connector_manifest_id)
    assert manifest is not None

    wh_caps = manifest.webhook_capabilities or {}
    if not wh_caps.get("supported", False):
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="webhooks_not_supported",
            message="Connector manifest declares that webhooks are not supported for this connection.",
        )

    # Signature verification when supported
    if wh_caps.get("signature_verification", False):
        sig_header_name = str(wh_caps.get("signature_header") or "X-Signature").lower()
        lowered_headers = {k.lower(): v for k, v in headers.items()}
        provided_sig = lowered_headers.get(sig_header_name, "")
        enc_secret = (conn.extra_config or {}).get("webhook_secret_encrypted")
        if not enc_secret:
            raise RCHError(
                status_code=400,
                error_category="configuration_error",
                code="webhook_secret_not_configured",
                message="Webhook signature verification is required but no webhook secret is configured.",
            )
        secret_dict = decrypt_secret_dict(
            enc_secret, key_version=(conn.extra_config or {}).get("webhook_secret_key_version")
        )
        expected_hex = hmac.new(
            secret_dict["webhook_secret"].encode("utf-8"), raw_body, hashlib.sha256
        ).hexdigest()
        provided_clean = provided_sig.removeprefix("sha256=").strip()
        if not hmac.compare_digest(provided_clean, expected_hex):
            record_audit_event(
                db,
                organization_id=conn.organization_id,
                connection_id=conn.id,
                operation="sync.webhook.verify",
                result="failure",
                error_category="authentication_error",
                message="Webhook HMAC signature verification failed.",
            )
            db.commit()
            raise RCHError(
                status_code=401,
                error_category="authentication_error",
                code="invalid_webhook_signature",
                message="Webhook signature verification failed.",
            )

    try:
        body = json.loads(raw_body.decode("utf-8"))
    except Exception as exc:
        raise RCHError(
            status_code=400,
            error_category="malformed_response",
            code="invalid_webhook_json",
            message="Webhook payload is not valid JSON.",
        ) from exc

    if not isinstance(body, dict):
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="invalid_webhook_payload",
            message="Webhook payload must be a JSON object.",
        )

    delivery_id = str(
        body.get("event_id")
        or body.get("delivery_id")
        or _payload_hash(body)
    )
    external_resource = str(body.get("resource") or "customers")
    canonical_entity_type = str(body.get("canonical_entity_type") or "customer")
    record_payload = body.get("data") if isinstance(body.get("data"), dict) else body
    ext_record_id = str(record_payload.get("ext_id") or record_payload.get("id") or delivery_id)

    corr = get_correlation_id()
    ev, is_dup = enqueue_sync_event(
        db,
        organization_id=conn.organization_id,
        connection_id=conn.id,
        sync_run_id=None,
        source_mode="webhook",
        external_resource=external_resource,
        canonical_entity_type=canonical_entity_type,
        external_record_id=ext_record_id,
        dedup_key=f"wh:{delivery_id}",
        payload=record_payload,
        correlation_id=corr,
    )
    db.commit()

    if is_dup:
        record_audit_event(
            db,
            organization_id=conn.organization_id,
            connection_id=conn.id,
            event_id=ev.id,
            correlation_id=corr,
            operation="sync.webhook.deduplicated",
            result="success",
            message=f"Deduplicated repeat webhook delivery '{delivery_id}'.",
        )
        db.commit()
        return WebhookIngestResponse(
            accepted=True,
            deduplicated=True,
            event_id=ev.id,
            status=ev.status,
            correlation_id=corr,
        )

    # Dispatch outbox to RabbitMQ and process
    dispatch_pending_outbox(db, limit=10)
    processed = process_sync_event(db, organization_id=conn.organization_id, sync_event_id=ev.id)
    return WebhookIngestResponse(
        accepted=True,
        deduplicated=False,
        event_id=ev.id,
        status=processed.status,
        correlation_id=corr,
    )


def trigger_sync_run(
    db: Session, ctx: TenantContext, payload: TriggerSyncRequest
) -> SyncRunResponse:
    """Execute manual/backfill/scheduled_poll/reconciliation sync through the unified SyncEvent pipeline."""
    conn = db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.id == payload.connection_id,
            IntegrationConnection.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if conn is None:
        raise NotFoundError("IntegrationConnection", payload.connection_id)

    checkpoint = db.execute(
        select(SyncCheckpoint).where(
            SyncCheckpoint.connection_id == conn.id,
            SyncCheckpoint.external_resource == payload.external_resource,
        )
    ).scalar_one_or_none()
    cursor_before = None if payload.mode.value in ("backfill", "reconciliation") else (
        checkpoint.cursor_value if checkpoint else None
    )

    corr = get_correlation_id()
    run = SyncRun(
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        mode=payload.mode.value,
        external_resource=payload.external_resource,
        canonical_entity_type=payload.canonical_entity_type,
        status="running",
        cursor_before=cursor_before,
        correlation_id=corr,
    )
    db.add(run)
    db.flush()

    try:
        query_params = {"cursor": cursor_before} if cursor_before else {}
        exec_res = execute_connection_request(
            db,
            ctx,
            conn.id,
            ExecuteRequestInput(
                resource_name=payload.resource_operation_name,
                query_params=query_params,
                paginate=True,
            ),
        )
        items = exec_res.items if exec_res.items is not None else (
            [exec_res.data] if isinstance(exec_res.data, dict) else []
        )

        event_ids: list[uuid.UUID] = []
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            ext_id = str(item.get("ext_id") or item.get("id") or f"item-{idx}")
            p_hash = _payload_hash(item)
            dedup_key = f"{payload.mode.value}:{payload.external_resource}:{ext_id}:{p_hash[:16]}"
            ev, is_dup = enqueue_sync_event(
                db,
                organization_id=ctx.organization_id,
                connection_id=conn.id,
                sync_run_id=run.id,
                source_mode=payload.mode.value,
                external_resource=payload.external_resource,
                canonical_entity_type=payload.canonical_entity_type,
                external_record_id=ext_id,
                dedup_key=dedup_key,
                payload=item,
                max_attempts=payload.max_attempts,
                correlation_id=corr,
            )
            if is_dup:
                run.events_deduplicated += 1
            else:
                run.events_enqueued += 1
                event_ids.append(ev.id)

        # Update durable checkpoint
        next_cursor = None
        if isinstance(exec_res.data, dict):
            next_cursor = exec_res.data.get("next_cursor")
        now = utcnow()
        if checkpoint is None:
            checkpoint = SyncCheckpoint(
                organization_id=ctx.organization_id,
                connection_id=conn.id,
                external_resource=payload.external_resource,
                canonical_entity_type=payload.canonical_entity_type,
                cursor_value=str(next_cursor) if next_cursor is not None else str(len(items)),
                last_polled_at=now,
                next_poll_at=now + timedelta(seconds=60),
            )
            db.add(checkpoint)
        else:
            checkpoint.cursor_value = (
                str(next_cursor) if next_cursor is not None else str(len(items))
            )
            checkpoint.last_polled_at = now
            checkpoint.next_poll_at = now + timedelta(seconds=checkpoint.poll_interval_seconds)

        run.cursor_after = checkpoint.cursor_value
        db.commit()

        dispatch_pending_outbox(db, limit=100)

        if payload.process_immediately:
            for ev_id in event_ids:
                res = process_sync_event(
                    db,
                    organization_id=ctx.organization_id,
                    sync_event_id=ev_id,
                    actor_user_id=ctx.user_id,
                )
                if res.status in ("processed", "loop_prevented"):
                    run.events_processed += 1
                elif res.status == "awaiting_review":
                    pass
                elif res.status == "dead_lettered":
                    run.events_dead_lettered += 1
                    run.events_failed += 1
                else:
                    run.events_failed += 1

        run.status = (
            "partial_failure"
            if (run.events_failed > 0 and run.events_processed > 0)
            else ("failed" if run.events_failed > 0 else "completed")
        )
        run.completed_at = utcnow()
        db.commit()
        db.refresh(run)
        return _run_to_resp(run)
    except Exception as exc:
        run.status = "failed"
        run.error_message = exc.message if isinstance(exc, RCHError) else str(exc)
        run.completed_at = utcnow()
        db.commit()
        db.refresh(run)
        raise


def replay_sync_event(
    db: Session,
    ctx: TenantContext,
    event_id: uuid.UUID,
    *,
    process_immediately: bool = True,
) -> SyncEventResponse:
    event = db.execute(
        select(SyncEvent).where(
            SyncEvent.id == event_id,
            SyncEvent.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if event is None:
        raise NotFoundError("SyncEvent", event_id)

    event.status = "pending"
    event.attempt_count = 0
    event.replay_count += 1
    event.next_retry_at = None
    event.last_error_category = None
    event.last_error_message = None

    db.add(
        OutboxEvent(
            organization_id=ctx.organization_id,
            aggregate_type="sync_event",
            aggregate_id=event.id,
            event_type="sync.event.replayed",
            payload={
                "type": "sync.event.process",
                "organization_id": str(ctx.organization_id),
                "connection_id": str(event.connection_id),
                "sync_event_id": str(event.id),
                "correlation_id": get_correlation_id(),
            },
            correlation_id=get_correlation_id(),
            status="pending",
        )
    )
    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=event.connection_id,
        sync_run_id=event.sync_run_id,
        event_id=event.id,
        operation="sync.event.replay",
        result="success",
        message=f"Operator replayed sync event (replay #{event.replay_count}).",
    )
    db.commit()
    dispatch_pending_outbox(db, limit=10)
    if process_immediately:
        return process_sync_event(
            db,
            organization_id=ctx.organization_id,
            sync_event_id=event.id,
            actor_user_id=ctx.user_id,
        )
    db.refresh(event)
    return _event_to_resp(event)


def list_sync_runs(db: Session, ctx: TenantContext) -> list[SyncRunResponse]:
    rows = (
        db.execute(
            select(SyncRun)
            .where(SyncRun.organization_id == ctx.organization_id)
            .order_by(SyncRun.started_at.desc())
            .limit(100)
        )
        .scalars()
        .all()
    )
    return [_run_to_resp(r) for r in rows]


def list_sync_events(
    db: Session,
    ctx: TenantContext,
    *,
    status_filter: str | None = None,
) -> list[SyncEventResponse]:
    filters = [SyncEvent.organization_id == ctx.organization_id]
    if status_filter:
        filters.append(SyncEvent.status == status_filter)
    rows = (
        db.execute(
            select(SyncEvent)
            .where(*filters)
            .order_by(SyncEvent.created_at.desc())
            .limit(100)
        )
        .scalars()
        .all()
    )
    return [_event_to_resp(r) for r in rows]


def list_checkpoints(db: Session, ctx: TenantContext) -> list[SyncCheckpointResponse]:
    rows = (
        db.execute(
            select(SyncCheckpoint)
            .where(SyncCheckpoint.organization_id == ctx.organization_id)
            .order_by(SyncCheckpoint.updated_at.desc())
        )
        .scalars()
        .all()
    )
    return [
        SyncCheckpointResponse(
            id=r.id,
            connection_id=r.connection_id,
            external_resource=r.external_resource,
            canonical_entity_type=r.canonical_entity_type,
            cursor_value=r.cursor_value,
            poll_interval_seconds=r.poll_interval_seconds,
            last_polled_at=r.last_polled_at,
            next_poll_at=r.next_poll_at,
        )
        for r in rows
    ]
