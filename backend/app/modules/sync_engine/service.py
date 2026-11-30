from __future__ import annotations

import hashlib
import hmac
import json
import logging
import random
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.crypto import decrypt_secret_dict, encrypt_secret_dict
from app.core.database import utcnow
from app.core.errors import NotFoundError, RCHError
from app.core.messaging import publish_sync_message
from app.core.security import MemberRole, TenantContext
from app.core.telemetry import get_correlation_id
from app.modules.audit.models import AuditEvent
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
    Reservation,
    SalesOrder,
    SalesOrderLine,
    StockMovement,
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
from app.modules.integration_engine.models import IntegrationConnection, IntegrationDefinition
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
    SyncMode,
    SyncRunResponse,
    TriggerSyncRequest,
    WebhookIngestResponse,
)
from app.modules.sync_engine.webhooks import (
    enforce_webhook_rate_limit,
    normalize_and_validate_webhook_events,
    release_replay_token,
    verify_provider_webhook,
)

logger = logging.getLogger("rch.sync_engine")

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
    try:
        with db.begin_nested():
            db.add(ev)
            db.flush()
    except IntegrityError:
        existing_concurrent = db.execute(
            select(SyncEvent).where(
                SyncEvent.organization_id == organization_id,
                SyncEvent.connection_id == connection_id,
                SyncEvent.dedup_key == dedup_key,
            )
        ).scalar_one_or_none()
        if existing_concurrent is not None:
            return existing_concurrent, True
        raise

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
    """Claim pending OutboxEvent rows with SKIP LOCKED, publish with confirms, then mark dispatched."""
    claimed = (
        db.execute(
            select(OutboxEvent)
            .where(OutboxEvent.status == "pending")
            .order_by(OutboxEvent.created_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        .scalars()
        .all()
    )
    if not claimed:
        return 0

    claimed_items: list[tuple[uuid.UUID, dict[str, Any], str, str, int]] = []
    for row in claimed:
        row.status = "dispatching"
        row.publish_attempts += 1
        claimed_items.append(
            (
                row.id,
                dict(row.payload),
                row.correlation_id,
                str(row.organization_id),
                row.publish_attempts,
            )
        )
    # Release DB row locks before RabbitMQ network I/O
    db.commit()

    published = 0
    for row_id, payload, corr_id, org_id, attempts in claimed_items:
        row = db.get(OutboxEvent, row_id)
        if row is None:
            continue
        try:
            publish_sync_message(
                payload,
                correlation_id=corr_id,
                organization_id=org_id,
            )
            row.status = "published"
            row.published_at = utcnow()
            row.last_error = None
            published += 1
        except Exception as exc:
            row.last_error = str(exc)
            row.status = "failed" if attempts >= 5 else "pending"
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


def _decimal_or_default(value: Any, default: Decimal) -> Decimal:
    return Decimal(str(value)) if value is not None else default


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

    from app.modules.governance.history_service import is_tombstoned

    if is_tombstoned(
        db,
        organization_id=org_id,
        canonical_entity_type=entity_type,
        external_record_id=event.external_record_id,
    ):
        return _UpsertResult(entity_id=None)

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
                unit_cost=_decimal_or_default(canonical_data.get("unit_cost"), Decimal("0")),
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

        # A CRM order line may arrive before its IMS product record. When the product is
        # later synchronized, resolve any matching tenant-local orphan lines by their
        # canonical SKU so procurement and receipt accounting retain the product FK.
        if obj.sku:
            unresolved_lines = db.execute(
                select(SalesOrderLine).where(
                    SalesOrderLine.organization_id == org_id,
                    SalesOrderLine.product_id.is_(None),
                    func.upper(func.trim(SalesOrderLine.sku)) == func.upper(func.trim(obj.sku)),
                )
            ).scalars().all()
            for unresolved_line in unresolved_lines:
                unresolved_line.product_id = obj.id
                if unresolved_line.unknown_fields and "unresolved_product_sku" in unresolved_line.unknown_fields:
                    unresolved_line.unknown_fields = {
                        key: value
                        for key, value in unresolved_line.unknown_fields.items()
                        if key != "unresolved_product_sku"
                    }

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

        on_hand = _decimal_or_default(canonical_data.get("on_hand_qty"), Decimal("0"))
        reserved = _decimal_or_default(canonical_data.get("reserved_qty"), Decimal("0"))
        avail = _decimal_or_default(canonical_data.get("available_qty"), on_hand - reserved)
        if on_hand < 0 or reserved < 0 or avail < 0:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="negative_inventory_quantity",
                message="Inventory quantities (on_hand_qty, reserved_qty, available_qty) must be non-negative.",
            )

        bal_stmt = (
            select(InventoryBalance)
            .where(
                InventoryBalance.organization_id == org_id,
                InventoryBalance.product_id == prod.id,
                InventoryBalance.location_id == loc.id,
            )
            .with_for_update()
        )
        bal = db.execute(bal_stmt).scalar_one_or_none()
        created = False
        if bal is None:
            candidate = InventoryBalance(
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
            try:
                with db.begin_nested():
                    db.add(candidate)
                    db.flush()
                bal = candidate
                created = True
            except IntegrityError:
                bal = db.execute(bal_stmt).scalar_one_or_none()
                if bal is None:
                    raise

        if not created:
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
        customer_id: uuid.UUID | None = None
        customer_ext_id = canonical_data.get("customer_ext_id")
        if customer_ext_id:
            customer_link = db.execute(
                select(ExternalRecordLink).where(
                    ExternalRecordLink.organization_id == org_id,
                    ExternalRecordLink.connection_id == event.connection_id,
                    ExternalRecordLink.canonical_entity_type == "customer",
                    ExternalRecordLink.external_record_id == str(customer_ext_id),
                )
            ).scalar_one_or_none()
            if customer_link is None:
                raise RCHError(
                    status_code=422,
                    error_category="validation_error",
                    code="unresolved_sales_order_customer",
                    message=(
                        f"SalesOrder '{order_num}' references customer '{customer_ext_id}', "
                        "but that customer has not been synchronized for this connection."
                    ),
                    details={"order_number": order_num, "customer_ext_id": str(customer_ext_id)},
                )
            customer = db.execute(
                select(Customer).where(
                    Customer.id == customer_link.canonical_entity_id,
                    Customer.organization_id == org_id,
                )
            ).scalar_one_or_none()
            if customer is None:
                raise RCHError(
                    status_code=422,
                    error_category="validation_error",
                    code="unresolved_sales_order_customer",
                    message=(
                        f"SalesOrder '{order_num}' references a customer link whose canonical "
                        "record no longer exists."
                    ),
                )
            customer_id = customer.id

        order = db.execute(
            select(SalesOrder).where(
                SalesOrder.organization_id == org_id, SalesOrder.order_number == order_num
            )
        ).scalar_one_or_none()
        if order is None:
            order = SalesOrder(
                organization_id=org_id,
                customer_id=customer_id,
                order_number=order_num,
                status=str(canonical_data.get("status") or "confirmed"),
                total_amount=_decimal_or_default(canonical_data.get("total_amount"), Decimal("0")),
                currency=str(canonical_data.get("currency") or "USD"),
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
                extensions=extensions,
                unknown_fields=unknown_fields,
            )
            db.add(order)
            db.flush()
        else:
            if customer_id is not None and order.customer_id not in (None, customer_id):
                raise RCHError(
                    status_code=409,
                    error_category="conflict",
                    code="sales_order_customer_conflict",
                    message=(
                        f"SalesOrder '{order_num}' already belongs to a different canonical customer; "
                        "manual identity review is required."
                    ),
                )
            if order.customer_id is None and customer_id is not None:
                order.customer_id = customer_id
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

    elif entity_type == "sales_order_line":
        so_id: uuid.UUID | None = None
        so_uuid_raw = canonical_data.get("sales_order_id")
        so_ext = canonical_data.get("sales_order_ext_id")
        order_num = canonical_data.get("order_number")
        if so_uuid_raw:
            parsed_so_id = _parse_uuid_or_none(so_uuid_raw)
            if parsed_so_id is None:
                raise RCHError(
                    status_code=422,
                    error_category="validation_error",
                    code="invalid_sales_order_id",
                    message=f"Invalid sales_order_id '{so_uuid_raw}'.",
                )
            so_row = db.execute(
                select(SalesOrder).where(
                    SalesOrder.id == parsed_so_id,
                    SalesOrder.organization_id == org_id,
                )
            ).scalar_one_or_none()
            if so_row is not None:
                so_id = so_row.id
        if so_id is None and so_ext:
            so_link = db.execute(
                select(ExternalRecordLink).where(
                    ExternalRecordLink.organization_id == org_id,
                    ExternalRecordLink.connection_id == event.connection_id,
                    ExternalRecordLink.canonical_entity_type == "sales_order",
                    ExternalRecordLink.external_record_id == str(so_ext),
                )
            ).scalar_one_or_none()
            if so_link is not None:
                so_id = so_link.canonical_entity_id
        if so_id is None and order_num:
            so_row = db.execute(
                select(SalesOrder).where(
                    SalesOrder.organization_id == org_id,
                    SalesOrder.order_number == str(order_num),
                )
            ).scalar_one_or_none()
            if so_row is not None:
                so_id = so_row.id
        if so_id is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="unresolved_parent_sales_order",
                message="Cannot materialize sales_order_line: parent SalesOrder could not be resolved within organization.",
            )

        qty_raw = canonical_data.get("quantity")
        price_raw = canonical_data.get("unit_price")
        if qty_raw is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_line_quantity",
                message="SalesOrderLine quantity is required.",
            )
        if price_raw is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_line_unit_price",
                message="SalesOrderLine unit_price is required.",
            )
        qty = Decimal(str(qty_raw))
        u_price = Decimal(str(price_raw))
        if qty <= 0:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_line_quantity",
                message=f"SalesOrderLine quantity must be positive (got {qty}).",
            )
        if u_price < 0:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_line_unit_price",
                message=f"SalesOrderLine unit_price must be non-negative (got {u_price}).",
            )

        line_num = canonical_data.get("line_number")
        if line_num is not None and int(line_num) < 1:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_line_number",
                message=f"SalesOrderLine line_number must be >= 1 (got {line_num}).",
            )

        unresolved_sol: dict[str, Any] = dict(unknown_fields)
        prod_id: uuid.UUID | None = None
        prod_ext = canonical_data.get("product_ext_id")
        sku = str(canonical_data["sku"]).strip()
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
                prod_id = prod_link.canonical_entity_id
            else:
                parsed_prod_uuid = _parse_uuid_or_none(prod_ext)
                if parsed_prod_uuid is not None:
                    prod_row = db.execute(
                        select(Product).where(
                            Product.id == parsed_prod_uuid,
                            Product.organization_id == org_id,
                        )
                    ).scalar_one_or_none()
                    if prod_row is None:
                        raise RCHError(
                            status_code=422,
                            error_category="validation_error",
                            code="product_not_found",
                            message=f"Product '{prod_ext}' was not found for this organization.",
                        )
                    prod_id = prod_row.id

        if prod_id is None and sku:
            prod = db.execute(
                select(Product).where(
                    Product.organization_id == org_id,
                    func.upper(func.trim(Product.sku)) == sku.upper(),
                )
            ).scalar_one_or_none()
            if prod is not None:
                prod_id = prod.id
            else:
                unresolved_sol["unresolved_product_sku"] = sku

        sol = (
            db.execute(
                select(SalesOrderLine).where(
                    SalesOrderLine.id == link.canonical_entity_id,
                    SalesOrderLine.organization_id == org_id,
                )
            ).scalar_one_or_none()
            if link
            else None
        )
        if sol is None and line_num is not None:
            sol = db.execute(
                select(SalesOrderLine).where(
                    SalesOrderLine.organization_id == org_id,
                    SalesOrderLine.sales_order_id == so_id,
                    SalesOrderLine.line_number == int(line_num),
                )
            ).scalar_one_or_none()

        if sol is None:
            sol = SalesOrderLine(
                organization_id=org_id,
                sales_order_id=so_id,
                line_number=int(line_num) if line_num is not None else None,
                product_id=prod_id,
                sku=sku,
                uom=canonical_data.get("uom"),
                quantity=qty,
                unit_price=u_price,
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
                extensions=extensions,
                unknown_fields=unresolved_sol,
            )
            db.add(sol)
            db.flush()
        else:
            applied = _apply_owned_fields(
                db,
                org_id=org_id,
                entity_type="sales_order_line",
                obj=sol,
                event=event,
                updates={
                    "quantity": qty,
                    "unit_price": u_price,
                    "uom": canonical_data.get("uom"),
                },
                numeric_fields=frozenset({"quantity", "unit_price"}),
            )
            if applied:
                sol.provenance = provenance
                sol.unknown_fields = {**sol.unknown_fields, **unresolved_sol}
        entity_id = sol.id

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

        qty = _decimal_or_default(canonical_data.get("quantity"), Decimal("0"))
        u_price = _decimal_or_default(canonical_data.get("unit_price"), Decimal("0"))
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
        if po_ref_id is None and po_num:
            po_row = db.execute(
                select(PurchaseOrderReference).where(
                    PurchaseOrderReference.organization_id == org_id,
                    PurchaseOrderReference.po_number == str(po_num),
                )
            ).scalar_one_or_none()
            if po_row is not None:
                po_ref_id = po_row.id

        if po_ref_id is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="unresolved_purchase_order",
                message="Cannot materialize goods_receipt: parent PurchaseOrderReference could not be resolved.",
            )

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
                raise RCHError(
                    status_code=422,
                    error_category="validation_error",
                    code="unresolved_inventory_location",
                    message=f"Cannot materialize goods_receipt: inventory location '{loc_code}' could not be resolved.",
                )

        # Global Lock Order (4H.3.1): Lock PurchaseOrderReference BEFORE GoodsReceipt
        db.execute(
            select(PurchaseOrderReference)
            .where(
                PurchaseOrderReference.id == po_ref_id,
                PurchaseOrderReference.organization_id == org_id,
            )
            .with_for_update()
        ).scalar_one_or_none()

        rec_dt = _parse_iso_dt(canonical_data.get("received_at")) or utcnow()
        gr = db.execute(
            select(GoodsReceipt)
            .where(
                GoodsReceipt.organization_id == org_id,
                GoodsReceipt.receipt_number == rec_num,
            )
            .with_for_update()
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
        # Phase 4H.3.1 Global Lock Order:
        # 1) Non-locking lookup of parent GoodsReceipt ID & PurchaseOrderReference ID
        gr_lookup: GoodsReceipt | None = None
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
                gr_lookup = db.execute(
                    select(GoodsReceipt).where(
                        GoodsReceipt.id == gr_link.canonical_entity_id,
                        GoodsReceipt.organization_id == org_id,
                    )
                ).scalar_one_or_none()
        if gr_lookup is None and rec_num:
            gr_lookup = db.execute(
                select(GoodsReceipt).where(
                    GoodsReceipt.organization_id == org_id,
                    GoodsReceipt.receipt_number == str(rec_num),
                )
            ).scalar_one_or_none()
        if gr_lookup is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="unresolved_parent_goods_receipt",
                message="Cannot materialize goods_receipt_line: parent GoodsReceipt could not be resolved.",
            )
        if gr_lookup.purchase_order_reference_id is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="unresolved_purchase_order",
                message="Cannot materialize goods_receipt_line: parent GoodsReceipt has no resolved PurchaseOrderReference.",
            )

        # 2) Lock PurchaseOrderReference -> PurchaseOrderLines (id asc) -> GoodsReceipt
        po_locked = db.execute(
            select(PurchaseOrderReference)
            .where(
                PurchaseOrderReference.id == gr_lookup.purchase_order_reference_id,
                PurchaseOrderReference.organization_id == org_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if po_locked is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="unresolved_purchase_order",
                message="Cannot materialize goods_receipt_line: PurchaseOrderReference was not found.",
            )
        po_lines_locked = list(
            db.execute(
                select(PurchaseOrderLine)
                .where(
                    PurchaseOrderLine.organization_id == org_id,
                    PurchaseOrderLine.purchase_order_id == po_locked.id,
                )
                .order_by(PurchaseOrderLine.id.asc())
                .with_for_update()
            )
            .scalars()
            .all()
        )
        gr_row = db.execute(
            select(GoodsReceipt)
            .where(
                GoodsReceipt.id == gr_lookup.id,
                GoodsReceipt.organization_id == org_id,
            )
            .with_for_update()
        ).scalar_one()
        if gr_row.location_id is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="unresolved_inventory_location",
                message="Cannot materialize goods_receipt_line: parent GoodsReceipt has no resolved InventoryLocation.",
            )

        # Resolve PurchaseOrderLine from already-locked po_lines_locked
        pol: PurchaseOrderLine | None = None
        pol_ext = canonical_data.get("purchase_order_line_ext_id")
        sku = canonical_data.get("sku")
        po_lines_by_id = {p.id: p for p in po_lines_locked}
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
                pol = po_lines_by_id.get(pol_link.canonical_entity_id)
                if pol is None:
                    # Check if it belongs to another PO in this tenant
                    other_pol = db.execute(
                        select(PurchaseOrderLine).where(
                            PurchaseOrderLine.id == pol_link.canonical_entity_id,
                            PurchaseOrderLine.organization_id == org_id,
                        )
                    ).scalar_one_or_none()
                    if other_pol is not None:
                        raise RCHError(
                            status_code=422,
                            error_category="validation_error",
                            code="purchase_order_line_mismatch",
                            message="PurchaseOrderLine does not belong to the GoodsReceipt's PurchaseOrderReference.",
                        )
        if pol is None and not pol_ext and sku:
            sku_norm = str(sku).strip().lower()
            pol_matches = [p for p in po_lines_locked if p.sku and p.sku.strip().lower() == sku_norm]
            if len(pol_matches) == 1:
                pol = pol_matches[0]
            elif len(pol_matches) > 1:
                raise RCHError(
                    status_code=422,
                    error_category="validation_error",
                    code="ambiguous_purchase_order_line",
                    message=f"Multiple PurchaseOrderLine records matched SKU '{sku}' on this PO.",
                )
        if pol is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="unresolved_purchase_order_line",
                message="Cannot materialize goods_receipt_line: PurchaseOrderLine could not be resolved.",
            )

        # Resolve and validate Product against PurchaseOrderLine
        prod: Product | None = None
        if sku:
            prod = db.execute(
                select(Product).where(
                    Product.organization_id == org_id,
                    func.lower(Product.sku) == str(sku).strip().lower(),
                )
            ).scalar_one_or_none()
            if prod is None:
                raise RCHError(
                    status_code=422,
                    error_category="validation_error",
                    code="unresolved_product",
                    message=f"Cannot materialize goods_receipt_line: product SKU '{sku}' was not found.",
                )
        elif pol.product_id is not None:
            prod = db.execute(
                select(Product).where(
                    Product.id == pol.product_id,
                    Product.organization_id == org_id,
                )
            ).scalar_one_or_none()

        if prod is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="unresolved_product",
                message="Cannot materialize goods_receipt_line: Product could not be resolved.",
            )
        if pol.product_id is not None and prod.id != pol.product_id:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="product_mismatch_with_po_line",
                message="Received product does not match the PurchaseOrderLine product.",
            )
        if pol.sku and sku and pol.sku.strip().lower() != str(sku).strip().lower():
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="product_mismatch_with_po_line",
                message="Received SKU does not match the PurchaseOrderLine SKU.",
            )

        # Validate UOM compatibility
        grl_uom = str(canonical_data["uom"]).strip() if canonical_data.get("uom") else None
        if grl_uom and pol.uom and grl_uom.lower() != pol.uom.strip().lower():
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="uom_mismatch",
                message=f"Receipt UOM '{grl_uom}' does not match PurchaseOrderLine UOM '{pol.uom}'.",
            )

        # Validate explicit receipt quantity semantics
        rec_qty = _decimal_or_default(canonical_data.get("received_quantity"), Decimal("0"))
        if canonical_data.get("accepted_quantity") is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_receipt_quantity",
                message="accepted_quantity must be explicitly provided for goods_receipt_line.",
            )
        acc_qty = Decimal(str(canonical_data["accepted_quantity"]))
        rej_qty = (
            Decimal(str(canonical_data["rejected_quantity"]))
            if canonical_data.get("rejected_quantity") is not None
            else Decimal("0")
        )
        dmg_qty = (
            Decimal(str(canonical_data["damaged_quantity"]))
            if canonical_data.get("damaged_quantity") is not None
            else Decimal("0")
        )

        if rec_qty < 0 or acc_qty < 0 or rej_qty < 0 or dmg_qty < 0:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="negative_receipt_quantity",
                message="Receipt quantities (received, accepted, rejected, damaged) must be nonnegative.",
            )
        if acc_qty > rec_qty or (acc_qty + rej_qty + dmg_qty) > rec_qty:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_receipt_quantity",
                message="accepted_quantity + rejected_quantity + damaged_quantity cannot exceed received_quantity.",
            )

        # Re-query ExternalRecordLink AFTER acquiring parent GoodsReceipt & PurchaseOrderLine
        # row locks so concurrent duplicate deliveries see the committed link and serialize cleanly.
        current_link = db.execute(
            select(ExternalRecordLink).where(
                ExternalRecordLink.organization_id == org_id,
                ExternalRecordLink.connection_id == event.connection_id,
                ExternalRecordLink.external_resource == event.external_resource,
                ExternalRecordLink.external_record_id == event.external_record_id,
            )
        ).scalar_one_or_none()
        if current_link is not None:
            link = current_link

        grl = (
            db.execute(
                select(GoodsReceiptLine)
                .where(
                    GoodsReceiptLine.id == link.canonical_entity_id,
                    GoodsReceiptLine.organization_id == org_id,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if link
            else None
        )

        # Cumulative over-receipt check across all receipts for this PurchaseOrderLine
        existing_received_q = select(func.coalesce(func.sum(GoodsReceiptLine.received_quantity), 0)).where(
            GoodsReceiptLine.organization_id == org_id,
            GoodsReceiptLine.purchase_order_line_id == pol.id,
        )
        if grl is not None:
            existing_received_q = existing_received_q.where(GoodsReceiptLine.id != grl.id)
        existing_received = Decimal(str(db.execute(existing_received_q).scalar_one() or 0))
        if existing_received + rec_qty > pol.quantity:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="over_receipt_not_permitted",
                message=(
                    f"Cumulative received quantity ({existing_received + rec_qty}) exceeds "
                    f"PurchaseOrderLine ordered quantity ({pol.quantity})."
                ),
            )

        if grl is None:
            grl = GoodsReceiptLine(
                organization_id=org_id,
                goods_receipt_id=gr_row.id,
                purchase_order_line_id=pol.id,
                product_id=prod.id,
                sku=prod.sku,
                received_quantity=rec_qty,
                accepted_quantity=acc_qty,
                rejected_quantity=rej_qty,
                damaged_quantity=dmg_qty,
                uom=grl_uom or pol.uom or prod.uom,
                accounting_status="pending",
                schema_version=CANONICAL_SCHEMA_VERSION,
                provenance=provenance,
                extensions=extensions,
                unknown_fields=dict(unknown_fields),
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
                    "damaged_quantity": dmg_qty,
                    "uom": grl_uom or pol.uom or prod.uom,
                },
                numeric_fields=frozenset(
                    {"received_quantity", "accepted_quantity", "rejected_quantity", "damaged_quantity"}
                ),
            )
            if applied:
                grl.provenance = provenance

        # Atomic, idempotent inventory accounting for accepted_quantity
        existing_receipt_mv = db.execute(
            select(StockMovement).where(
                StockMovement.organization_id == org_id,
                StockMovement.movement_type == "receipt",
                StockMovement.reference_type == "goods_receipt_line",
                StockMovement.reference_id == str(grl.id),
            )
        ).scalar_one_or_none()

        if existing_receipt_mv is not None or grl.accounting_status == "accounted":
            grl.accounting_status = "accounted"
            grl.accounted_at = grl.accounted_at or utcnow()
        elif acc_qty == Decimal("0"):
            grl.accounting_status = "skipped_zero_accepted"
            grl.accounted_at = utcnow()
        else:
            # Lock PurchaseRequest -> SalesOrder -> SalesOrderLines -> WorkflowExecution BEFORE InventoryBalance
            from app.modules.workflow_engine.models import WorkflowExecution

            pr_locked: PurchaseRequest | None = None
            order_locked: SalesOrder | None = None
            so_lines_locked: list[SalesOrderLine] = []
            wf_locked: WorkflowExecution | None = None
            if po_locked.purchase_request_id is not None:
                pr_locked = db.execute(
                    select(PurchaseRequest)
                    .where(
                        PurchaseRequest.id == po_locked.purchase_request_id,
                        PurchaseRequest.organization_id == org_id,
                    )
                    .with_for_update()
                ).scalar_one_or_none()
                if pr_locked is not None and pr_locked.sales_order_id is not None:
                    order_locked = db.execute(
                        select(SalesOrder)
                        .where(
                            SalesOrder.id == pr_locked.sales_order_id,
                            SalesOrder.organization_id == org_id,
                        )
                        .with_for_update()
                    ).scalar_one_or_none()
                    if order_locked is not None:
                        so_lines_locked = list(
                            db.execute(
                                select(SalesOrderLine)
                                .where(
                                    SalesOrderLine.organization_id == org_id,
                                    SalesOrderLine.sales_order_id == order_locked.id,
                                )
                                .order_by(SalesOrderLine.id.asc())
                                .with_for_update()
                            )
                            .scalars()
                            .all()
                        )
                        wf_locked = db.execute(
                            select(WorkflowExecution)
                            .where(
                                WorkflowExecution.organization_id == org_id,
                                WorkflowExecution.context_payload["sales_order_id"].astext == str(order_locked.id),
                                WorkflowExecution.status.in_(
                                    ("awaiting_receipt", "partially_received", "completed")
                                ),
                            )
                            .order_by(WorkflowExecution.started_at.desc())
                            .with_for_update()
                        ).scalar_one_or_none()

            bal = db.execute(
                select(InventoryBalance)
                .where(
                    InventoryBalance.organization_id == org_id,
                    InventoryBalance.product_id == prod.id,
                    InventoryBalance.location_id == gr_row.location_id,
                )
                .with_for_update()
            ).scalar_one_or_none()
            if bal is None:
                raise RCHError(
                    status_code=409,
                    error_category="inventory_reconciliation_error",
                    code="inventory_balance_missing",
                    message=(
                        f"InventoryBalance missing for product '{prod.id}' at location "
                        f"'{gr_row.location_id}' during goods receipt accounting."
                    ),
                )
            new_on_hand = bal.on_hand_qty + acc_qty
            new_available = new_on_hand - bal.reserved_qty
            if new_on_hand < 0 or bal.reserved_qty < 0 or new_available < 0:
                raise RCHError(
                    status_code=409,
                    error_category="inventory_reconciliation_error",
                    code="inventory_invariant_violation",
                    message=(
                        f"Inventory invariant violation during goods receipt accounting: "
                        f"on_hand={new_on_hand}, reserved={bal.reserved_qty}, available={new_available}."
                    ),
                )
            bal.on_hand_qty = new_on_hand
            bal.available_qty = new_available
            bal.as_of_timestamp = utcnow()
            db.add(
                StockMovement(
                    organization_id=org_id,
                    product_id=prod.id,
                    location_id=gr_row.location_id,
                    movement_type="receipt",
                    quantity_delta=acc_qty,
                    reference_type="goods_receipt_line",
                    reference_id=str(grl.id),
                    schema_version=CANONICAL_SCHEMA_VERSION,
                )
            )
            grl.accounting_status = "accounted"
            grl.accounted_at = utcnow()
            record_audit_event(
                db,
                organization_id=org_id,
                actor_user_id=None,
                connection_id=event.connection_id,
                correlation_id=event.correlation_id,
                operation="goods_receipt.inventory_accounted",
                result="success",
                message=f"Accounted {acc_qty} accepted units for GoodsReceiptLine '{grl.id}'.",
                details={
                    "goods_receipt_id": str(gr_row.id),
                    "goods_receipt_line_id": str(grl.id),
                    "purchase_order_line_id": str(pol.id),
                    "product_id": str(prod.id),
                    "location_id": str(gr_row.location_id),
                    "accepted_quantity": float(acc_qty),
                    "rejected_quantity": float(rej_qty),
                    "damaged_quantity": float(dmg_qty),
                },
            )

            # Allocate newly accounted accepted_quantity to the linked SalesOrder's outstanding demand
            comp_state = (wf_locked.context_payload or {}).get("compensation_state") if wf_locked is not None else None
            order_loc = None
            if order_locked is not None:
                order_loc = (order_locked.extensions or {}).get("location_id") or (
                    (wf_locked.context_payload or {}).get("location_id") if wf_locked is not None else None
                )
            can_allocate = (
                order_locked is not None
                and order_locked.status not in ("cancelled", "failed")
                and comp_state not in ("pending", "uncertain", "external_released", "needs_human_intervention", "completed")
                and (order_loc is None or str(order_loc) == str(gr_row.location_id))
            )
            if can_allocate:
                remaining_to_alloc = acc_qty
                for sol in so_lines_locked:
                    if remaining_to_alloc <= 0:
                        break
                    if sol.product_id != prod.id:
                        continue
                    existing_sol_res = list(
                        db.execute(
                            select(Reservation).where(
                                Reservation.organization_id == org_id,
                                Reservation.sales_order_id == order_locked.id,
                                Reservation.sales_order_line_id == sol.id,
                                Reservation.status.in_(("pending", "confirmed", "uncertain")),
                            )
                        )
                        .scalars()
                        .all()
                    )
                    already_reserved = sum((r.quantity for r in existing_sol_res), Decimal("0"))
                    outstanding = max(sol.quantity - already_reserved, Decimal("0"))
                    alloc_qty = min(remaining_to_alloc, outstanding, bal.available_qty)
                    if alloc_qty > 0:
                        new_res = Reservation(
                            organization_id=org_id,
                            sales_order_id=order_locked.id,
                            sales_order_line_id=sol.id,
                            workflow_execution_id=wf_locked.id if wf_locked is not None else None,
                            product_id=prod.id,
                            location_id=gr_row.location_id,
                            quantity=alloc_qty,
                            status="confirmed",
                            schema_version=CANONICAL_SCHEMA_VERSION,
                        )
                        db.add(new_res)
                        db.flush()
                        bal.reserved_qty = bal.reserved_qty + alloc_qty
                        bal.available_qty = bal.on_hand_qty - bal.reserved_qty
                        db.add(
                            StockMovement(
                                organization_id=org_id,
                                product_id=prod.id,
                                location_id=gr_row.location_id,
                                movement_type="reservation",
                                quantity_delta=-alloc_qty,
                                reference_type="reservation",
                                reference_id=str(new_res.id),
                                schema_version=CANONICAL_SCHEMA_VERSION,
                            )
                        )
                        remaining_to_alloc -= alloc_qty
                        record_audit_event(
                            db,
                            organization_id=org_id,
                            actor_user_id=None,
                            connection_id=event.connection_id,
                            workflow_execution_id=wf_locked.id if wf_locked is not None else None,
                            correlation_id=event.correlation_id,
                            operation="goods_receipt.order_allocated",
                            result="success",
                            message=f"Allocated {alloc_qty} received units to SalesOrder '{order_locked.order_number}'.",
                            details={
                                "goods_receipt_line_id": str(grl.id),
                                "sales_order_id": str(order_locked.id),
                                "sales_order_line_id": str(sol.id),
                                "reservation_id": str(new_res.id),
                                "allocated_quantity": float(alloc_qty),
                            },
                        )
        db.flush()
        from app.modules.workflow_engine.service import reconcile_procurement_lifecycle

        reconcile_procurement_lifecycle(
            db,
            org_id,
            gr_row.purchase_order_reference_id,
            connection_id=event.connection_id,
            correlation_id=event.correlation_id,
        )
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
    from app.modules.governance.history_service import ENTITY_DOMAIN_MAP, record_historical_event

    record_historical_event(
        db,
        organization_id=org_id,
        domain=ENTITY_DOMAIN_MAP.get(entity_type, "sales"),
        event_type=f"sync.{entity_type}.upserted",
        canonical_entity_type=entity_type,
        canonical_entity_id=entity_id,
        idempotency_key=f"sync:{event.id}",
        sku=canonical_data.get("sku"),
        source_connection_id=event.connection_id,
        external_record_id=event.external_record_id,
        collection_method="sync",
        unit=canonical_data.get("uom"),
        unit_price=canonical_data.get("unit_price") or canonical_data.get("unit_cost"),
        currency=canonical_data.get("currency"),
        payload=canonical_data,
    )
    return _UpsertResult(entity_id=entity_id)


def _reconcile_sync_run(
    db: Session,
    *,
    organization_id: uuid.UUID,
    sync_run_id: uuid.UUID | None,
) -> None:
    """Atomically recalculate parent SyncRun counters and terminal status from actual SyncEvents."""
    if sync_run_id is None:
        return
    run = db.execute(
        select(SyncRun)
        .where(
            SyncRun.id == sync_run_id,
            SyncRun.organization_id == organization_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if run is None:
        return

    run_events = (
        db.execute(
            select(SyncEvent).where(
                SyncEvent.sync_run_id == run.id,
                SyncEvent.organization_id == organization_id,
            )
        )
        .scalars()
        .all()
    )
    if not run_events:
        return

    processed_count = sum(1 for e in run_events if e.status in ("processed", "loop_prevented"))
    dlq_count = sum(1 for e in run_events if e.status == "dead_lettered")
    awaiting_review_count = sum(1 for e in run_events if e.status == "awaiting_review")
    non_terminal_count = sum(1 for e in run_events if e.status in ("pending", "processing", "retrying"))

    run.events_processed = processed_count
    run.events_dead_lettered = dlq_count
    run.events_failed = dlq_count

    if non_terminal_count == 0:
        if dlq_count > 0 and (processed_count > 0 or awaiting_review_count > 0):
            run.status = "partial_failure"
        elif dlq_count > 0:
            run.status = "failed"
        else:
            run.status = "completed"
        if run.completed_at is None:
            run.completed_at = utcnow()
    else:
        if run.status in ("completed", "partial_failure", "failed"):
            run.status = "queued"
            run.completed_at = None


def process_sync_event(
    db: Session,
    *,
    organization_id: uuid.UUID,
    sync_event_id: uuid.UUID,
    actor_user_id: uuid.UUID | None = None,
    simulate_retryable_error: str | None = None,
    retry_after_seconds: int | None = None,
) -> SyncEventResponse:
    """Unified idempotent event processor with row locking, loop prevention, backoff/Retry-After, and DLQ."""
    event = db.execute(
        select(SyncEvent)
        .where(
            SyncEvent.id == sync_event_id,
            SyncEvent.organization_id == organization_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if event is None:
        raise NotFoundError("SyncEvent", sync_event_id)

    if event.status in ("processed", "loop_prevented", "awaiting_review"):
        sync_run_id = event.sync_run_id
        db.commit()
        if sync_run_id is not None:
            _reconcile_sync_run(db, organization_id=organization_id, sync_run_id=sync_run_id)
            db.commit()
        return _event_to_resp(event)

    # 1. Sync loop prevention (echo marker or identical hash already synced)
    if event.payload.get("_rch_origin") is True:
        event.status = "loop_prevented"
        event.processed_at = utcnow()
        sync_run_id = event.sync_run_id
        record_audit_event(
            db,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            connection_id=event.connection_id,
            sync_run_id=sync_run_id,
            event_id=event.id,
            correlation_id=event.correlation_id,
            operation="sync.event.loop_prevented",
            result="success",
            message="Skipped self-originated sync event to prevent sync loop.",
        )
        db.commit()
        _reconcile_sync_run(db, organization_id=organization_id, sync_run_id=sync_run_id)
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
        sync_run_id = event.sync_run_id
        record_audit_event(
            db,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            connection_id=event.connection_id,
            sync_run_id=sync_run_id,
            event_id=event.id,
            correlation_id=event.correlation_id,
            operation="sync.event.loop_prevented",
            result="success",
            message="Payload hash identical to last synced state; skipped echo update.",
        )
        db.commit()
        _reconcile_sync_run(db, organization_id=organization_id, sync_run_id=sync_run_id)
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

        if mapping is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="sync_mapping_required",
                message=(
                    f"No active field mapping configured for connection '{event.connection_id}' "
                    f"({event.external_resource} -> {event.canonical_entity_type})."
                ),
                details={
                    "connection_id": str(event.connection_id),
                    "external_resource": event.external_resource,
                    "canonical_entity_type": event.canonical_entity_type,
                    "sync_event_id": str(event.id),
                },
            )

        mapped = execute_mapping_rules(event.canonical_entity_type, mapping.rules, event.payload)
        if not mapped.valid:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="sync_mapping_validation_failed",
                message="; ".join(mapped.errors),
                details={
                    "connection_id": str(event.connection_id),
                    "external_resource": event.external_resource,
                    "canonical_entity_type": event.canonical_entity_type,
                    "sync_event_id": str(event.id),
                },
            )
        canonical_data = mapped.canonical_output
        unknown_fields = mapped.unknown_fields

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
            sync_run_id = event.sync_run_id
            db.commit()
            _reconcile_sync_run(db, organization_id=organization_id, sync_run_id=sync_run_id)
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
        sync_run_id = event.sync_run_id
        db.commit()
        _reconcile_sync_run(db, organization_id=organization_id, sync_run_id=sync_run_id)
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
                "error_code": exc.code if isinstance(exc, RCHError) else None,
                "external_resource": event.external_resource,
                "canonical_entity_type": event.canonical_entity_type,
                "attempt": event.attempt_count,
                "max_attempts": event.max_attempts,
                "next_retry_at": event.next_retry_at.isoformat() if event.next_retry_at else None,
            },
        )
        sync_run_id = event.sync_run_id
        db.commit()
        _reconcile_sync_run(db, organization_id=organization_id, sync_run_id=sync_run_id)
        db.commit()
        db.refresh(event)
        return _event_to_resp(event)


def ingest_webhook(
    db: Session,
    *,
    connection_id: uuid.UUID,
    raw_body: bytes,
    headers: dict[str, str],
    http_method: str = "POST",
    request_uri: str = "",
    client_ip: str = "unknown",
) -> WebhookIngestResponse:
    """Authenticate provider webhook, validate/normalize payload, and persist SyncEvent + OutboxEvent."""
    corr = get_correlation_id()
    conn = db.get(IntegrationConnection, connection_id)
    if conn is None:
        raise NotFoundError("IntegrationConnection", connection_id)

    if conn.status != "active":
        record_audit_event(
            db,
            organization_id=conn.organization_id,
            connection_id=conn.id,
            correlation_id=corr,
            operation="sync.webhook.rejected",
            result="failure",
            error_category="authorization_error",
            message=f"Rejected webhook for inactive connection (status='{conn.status}').",
            details={"code": "inactive_connection", "status": conn.status},
        )
        db.commit()
        raise RCHError(
            status_code=403,
            error_category="authorization_error",
            code="inactive_connection",
            message=f"Connection is not active (status='{conn.status}').",
        )

    manifest = db.get(ConnectorManifest, conn.connector_manifest_id)
    assert manifest is not None

    wh_caps = manifest.webhook_capabilities or {}
    if not wh_caps.get("supported", False):
        record_audit_event(
            db,
            organization_id=conn.organization_id,
            connection_id=conn.id,
            correlation_id=corr,
            operation="sync.webhook.rejected",
            result="failure",
            error_category="validation_error",
            message="Rejected webhook: provider manifest does not support webhooks.",
            details={"code": "webhooks_not_supported"},
        )
        db.commit()
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="webhooks_not_supported",
            message="Connector manifest declares that webhooks are not supported for this connection.",
        )

    replay_token: str | None = None
    try:
        enforce_webhook_rate_limit(connection_id=conn.id, client_ip=client_ip)
        try:
            replay_token = verify_provider_webhook(
                db,
                conn=conn,
                manifest=manifest,
                raw_body=raw_body,
                headers=headers,
                http_method=http_method,
                request_uri=request_uri,
            )
        except RCHError as verify_exc:
            if verify_exc.code != "webhook_replay_detected":
                raise
            # Signature & timestamp already passed; check if all events were already durably persisted.
            # If so, treat a same-(ts, sig) retry (e.g. lost HTTP ack) as an idempotent duplicate.
            normalized_events = normalize_and_validate_webhook_events(
                conn=conn,
                manifest=manifest,
                raw_body=raw_body,
            )
            dedup_keys = [f"wh:{item.delivery_id}" for item in normalized_events]
            existing_rows = (
                db.execute(
                    select(SyncEvent).where(
                        SyncEvent.organization_id == conn.organization_id,
                        SyncEvent.connection_id == conn.id,
                        SyncEvent.dedup_key.in_(dedup_keys),
                    )
                )
                .scalars()
                .all()
            )
            existing_by_key = {row.dedup_key: row for row in existing_rows}
            if len(existing_by_key) == len(set(dedup_keys)) and existing_rows:
                first_existing = existing_by_key[dedup_keys[0]]
                record_audit_event(
                    db,
                    organization_id=conn.organization_id,
                    connection_id=conn.id,
                    event_id=first_existing.id,
                    correlation_id=corr,
                    operation="sync.webhook.deduplicated",
                    result="success",
                    message=f"Deduplicated repeat same-signature webhook delivery ({len(existing_rows)} event(s)).",
                )
                db.commit()
                return WebhookIngestResponse(
                    accepted=True,
                    deduplicated=True,
                    event_id=first_existing.id,
                    status=first_existing.status,
                    events_enqueued=0,
                    event_ids=[existing_by_key[k].id for k in dedup_keys],
                    correlation_id=corr,
                )
            raise
        normalized_events = normalize_and_validate_webhook_events(
            conn=conn,
            manifest=manifest,
            raw_body=raw_body,
        )
    except RCHError as exc:
        release_replay_token(connection_id=conn.id, replay_token=replay_token)
        record_audit_event(
            db,
            organization_id=conn.organization_id,
            connection_id=conn.id,
            correlation_id=corr,
            operation="sync.webhook.rejected",
            result="failure",
            error_category=exc.error_category,
            message=exc.message,
            details={"code": exc.code},
        )
        db.commit()
        raise

    try:
        persisted_events: list[SyncEvent] = []
        all_duplicated = True
        for item in normalized_events:
            ev, is_dup = enqueue_sync_event(
                db,
                organization_id=conn.organization_id,
                connection_id=conn.id,
                sync_run_id=None,
                source_mode="webhook",
                external_resource=item.external_resource,
                canonical_entity_type=item.canonical_entity_type,
                external_record_id=item.external_record_id,
                dedup_key=f"wh:{item.delivery_id}",
                payload=item.payload,
                correlation_id=corr,
            )
            persisted_events.append(ev)
            if not is_dup:
                all_duplicated = False

        extra = dict(conn.extra_config or {})
        extra["last_webhook_received_at"] = utcnow().isoformat()
        conn.extra_config = extra

        first_ev = persisted_events[0]
        if all_duplicated:
            record_audit_event(
                db,
                organization_id=conn.organization_id,
                connection_id=conn.id,
                event_id=first_ev.id,
                correlation_id=corr,
                operation="sync.webhook.deduplicated",
                result="success",
                message=f"Deduplicated repeat webhook delivery ({len(persisted_events)} event(s)).",
            )
            db.commit()
            return WebhookIngestResponse(
                accepted=True,
                deduplicated=True,
                event_id=first_ev.id,
                status=first_ev.status,
                events_enqueued=0,
                event_ids=[e.id for e in persisted_events],
                correlation_id=corr,
            )

        record_audit_event(
            db,
            organization_id=conn.organization_id,
            connection_id=conn.id,
            event_id=first_ev.id,
            correlation_id=corr,
            operation="sync.webhook.accepted",
            result="success",
            message=f"Accepted and persisted {len(persisted_events)} webhook event(s).",
            details={"count": len(persisted_events), "provider": manifest.connector_key},
        )
        db.commit()
    except Exception:
        db.rollback()
        release_replay_token(connection_id=conn.id, replay_token=replay_token)
        raise

    # Dispatch outbox to RabbitMQ (production durable worker path)
    dispatch_pending_outbox(db, limit=max(10, len(persisted_events)))
    settings = get_settings()
    if settings.rch_sync_inline_in_tests and (settings.rch_env or "").strip().lower() == "test":
        for ev in persisted_events:
            first_ev_res = process_sync_event(
                db, organization_id=conn.organization_id, sync_event_id=ev.id
            )
        return WebhookIngestResponse(
            accepted=True,
            deduplicated=False,
            event_id=first_ev.id,
            status=first_ev_res.status,
            events_enqueued=len(persisted_events),
            event_ids=[e.id for e in persisted_events],
            correlation_id=corr,
        )

    return WebhookIngestResponse(
        accepted=True,
        deduplicated=False,
        event_id=first_ev.id,
        status=first_ev.status,
        events_enqueued=len(persisted_events),
        event_ids=[e.id for e in persisted_events],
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
        active_def = db.execute(
            select(IntegrationDefinition).where(
                IntegrationDefinition.connection_id == conn.id,
                IntegrationDefinition.organization_id == ctx.organization_id,
                IntegrationDefinition.status == "active",
            )
        ).scalar_one_or_none()
        if active_def is not None:
            target_res = next(
                (r for r in (active_def.resources or []) if r.get("name") == payload.resource_operation_name),
                None,
            )
            if target_res is not None and not _is_safe_poll_resource(target_res):
                raise RCHError(
                    status_code=403,
                    error_category="unsupported_capability",
                    code="sync_write_operation_forbidden",
                    message=f"Sync runs may only execute safe read/list operations, not '{payload.resource_operation_name}'.",
                )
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
            if next_cursor is not None:
                checkpoint.cursor_value = str(next_cursor)
            elif items:
                checkpoint.cursor_value = str(len(items))
            elif checkpoint.cursor_value is None:
                checkpoint.cursor_value = "0"
            checkpoint.last_polled_at = now
            checkpoint.next_poll_at = now + timedelta(seconds=checkpoint.poll_interval_seconds)

        run.cursor_after = checkpoint.cursor_value
        db.commit()

        if payload.process_immediately:
            # Mark outbox rows for inline-processed events so worker does not race
            if event_ids:
                db.execute(
                    update(OutboxEvent)
                    .where(
                        OutboxEvent.aggregate_id.in_(event_ids),
                        OutboxEvent.status == "pending",
                    )
                    .values(status="published", published_at=utcnow())
                )
                db.commit()
            for ev_id in event_ids:
                process_sync_event(
                    db,
                    organization_id=ctx.organization_id,
                    sync_event_id=ev_id,
                    actor_user_id=ctx.user_id,
                )
            if not event_ids:
                run.status = "completed"
                run.completed_at = utcnow()
                db.commit()
        else:
            run.status = "queued" if event_ids else "completed"
            if not event_ids:
                run.completed_at = utcnow()
            db.commit()
            if event_ids:
                dispatch_pending_outbox(db, limit=100)
        db.refresh(run)
        from app.modules.telegram.service import notify_tenant_event

        if run.status in ("completed", "failed"):
            notify_tenant_event(
                db,
                organization_id=ctx.organization_id,
                category="sync_events",
                title=f"Sync {run.status.capitalize()}",
                message=(
                    f"Resource '{run.external_resource}' -> '{run.canonical_entity_type}' "
                    f"finished with status '{run.status}' ({run.events_processed} processed, {run.events_failed} failed)."
                ),
            )
            db.commit()
        return _run_to_resp(run)
    except Exception as exc:
        run.status = "failed"
        run.error_message = exc.message if isinstance(exc, RCHError) else str(exc)
        run.completed_at = utcnow()
        from app.modules.telegram.service import notify_tenant_event

        notify_tenant_event(
            db,
            organization_id=ctx.organization_id,
            category="sync_events",
            title="Sync Failed",
            message=f"Sync run for '{run.external_resource}' failed: {run.error_message}",
        )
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
        select(SyncEvent)
        .where(
            SyncEvent.id == event_id,
            SyncEvent.organization_id == ctx.organization_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if event is None:
        raise NotFoundError("SyncEvent", event_id)
    if event.status in ("processed", "loop_prevented"):
        return _event_to_resp(event)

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
    if process_immediately:
        db.execute(
            update(OutboxEvent)
            .where(
                OutboxEvent.aggregate_id == event.id,
                OutboxEvent.status == "pending",
            )
            .values(status="published", published_at=utcnow())
        )
        db.commit()
        return process_sync_event(
            db,
            organization_id=ctx.organization_id,
            sync_event_id=event.id,
            actor_user_id=ctx.user_id,
        )
    dispatch_pending_outbox(db, limit=10)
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


_MUTATION_OP_PREFIXES = (
    "create_",
    "update_",
    "write_",
    "delete_",
    "unlink_",
    "post_",
    "put_",
    "patch_",
    "get_",
)


def _is_safe_poll_resource(res: dict[str, Any]) -> bool:
    """Allow safe GET list operations and explicitly safe Odoo JSON-RPC search_read list operations."""
    name = str(res.get("name") or "").strip().lower()
    if not name or name.startswith(_MUTATION_OP_PREFIXES):
        return False

    method = str(res.get("method") or "GET").upper()
    if method == "GET":
        return True

    if method == "POST":
        path = str(res.get("path") or "").strip().lower()
        extra = res.get("extra") if isinstance(res.get("extra"), dict) else {}
        if (
            name.startswith("list_")
            and (path == "/jsonrpc" or path.endswith("/jsonrpc"))
            and extra.get("odoo_method") == "search_read"
            and bool(extra.get("odoo_model"))
        ):
            return True
        protocol = str(res.get("protocol") or "").strip().lower()
        op_type = str(res.get("operation_type") or "").strip().lower()
        if (
            (protocol in ("graphql", "soap") or path in ("/graphql", "/soap") or path.endswith(("/graphql", "/soap")))
            and op_type not in ("create", "update", "delete", "mutation")
            and name.startswith(("list_", "read_", "get_", "discover_", "search_", "find_"))
        ):
            return True
        return False

    return False


def _resolve_poll_operation_name(
    resources: list[dict[str, Any]] | None, external_resource: str
) -> str | None:
    """Find the safe read/list operation name in an IntegrationDefinition for the checkpoint resource."""
    if not resources:
        return None
    target = external_resource.strip().lower()
    list_name = f"list_{target}"
    # 1. Exact match on list_<resource>
    for res in resources:
        if not isinstance(res, dict) or not _is_safe_poll_resource(res):
            continue
        name = str(res.get("name") or "")
        if name.lower() == list_name:
            return name
    # 2. Exact match on <resource>
    for res in resources:
        if not isinstance(res, dict) or not _is_safe_poll_resource(res):
            continue
        name = str(res.get("name") or "")
        if name.lower() == target:
            return name
    # 3. Safe resource whose path or name references the resource
    for res in resources:
        if not isinstance(res, dict) or not _is_safe_poll_resource(res):
            continue
        name = str(res.get("name") or "")
        path = str(res.get("path") or "").lower()
        if f"/{target}" in path or target in name.lower():
            return name
    return None


def recover_stuck_jobs(
    db: Session,
    *,
    stale_event_timeout_seconds: int | None = None,
    stale_run_timeout_seconds: int | None = None,
    limit: int = 50,
) -> dict[str, int]:
    """Safely recover abandoned processing SyncEvents and stale running SyncRuns."""
    settings = get_settings()
    event_timeout = (
        stale_event_timeout_seconds
        if stale_event_timeout_seconds is not None
        else settings.rch_stale_event_timeout_seconds
    )
    run_timeout = (
        stale_run_timeout_seconds
        if stale_run_timeout_seconds is not None
        else settings.rch_stale_run_timeout_seconds
    )
    now = utcnow()
    event_cutoff = now - timedelta(seconds=event_timeout)
    run_cutoff = now - timedelta(seconds=run_timeout)

    events_recovered = 0
    events_dead_lettered = 0
    runs_recovered = 0

    stale_events = (
        db.execute(
            select(SyncEvent)
            .where(
                SyncEvent.status == "processing",
                SyncEvent.updated_at <= event_cutoff,
            )
            .order_by(SyncEvent.updated_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        .scalars()
        .all()
    )

    for ev in stale_events:
        if ev.attempt_count < ev.max_attempts:
            backoff = compute_backoff_seconds(ev.attempt_count)
            ev.status = "retrying"
            ev.next_retry_at = now + timedelta(seconds=backoff)
            ev.last_error_category = "stale_processing_timeout"
            ev.last_error_message = (
                f"Recovered stale processing event after {event_timeout}s timeout."
            )
            events_recovered += 1
        else:
            ev.status = "dead_lettered"
            ev.next_retry_at = None
            ev.last_error_category = "stale_processing_timeout"
            ev.last_error_message = (
                f"Dead-lettered stale processing event after exhausting max_attempts ({ev.max_attempts})."
            )
            events_dead_lettered += 1

        record_audit_event(
            db,
            organization_id=ev.organization_id,
            actor_user_id=None,
            connection_id=ev.connection_id,
            sync_run_id=ev.sync_run_id,
            event_id=ev.id,
            correlation_id=ev.correlation_id,
            operation="sync.event.recover",
            result="success",
            error_category="stale_processing_timeout",
            message=f"Recovered stale SyncEvent into '{ev.status}'.",
            details={
                "previous_status": "processing",
                "new_status": ev.status,
                "attempt_count": ev.attempt_count,
                "max_attempts": ev.max_attempts,
                "timeout_seconds": event_timeout,
            },
        )

    stale_runs = (
        db.execute(
            select(SyncRun)
            .where(
                SyncRun.status.in_(("running", "queued")),
                SyncRun.updated_at <= run_cutoff,
            )
            .order_by(SyncRun.updated_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        .scalars()
        .all()
    )

    for run in stale_runs:
        prev_status = run.status
        run_events = (
            db.execute(
                select(SyncEvent).where(
                    SyncEvent.sync_run_id == run.id,
                    SyncEvent.organization_id == run.organization_id,
                )
            )
            .scalars()
            .all()
        )
        active_count = sum(1 for e in run_events if e.status in ("pending", "retrying", "processing"))
        processed_count = sum(1 for e in run_events if e.status in ("processed", "loop_prevented"))
        dlq_count = sum(1 for e in run_events if e.status == "dead_lettered")
        awaiting_review_count = sum(1 for e in run_events if e.status == "awaiting_review")

        # Preserve active queued runs that still have non-terminal events
        if prev_status == "queued" and active_count > 0:
            continue

        if active_count > 0:
            run.status = "queued"
            run.error_message = (
                f"Recovered stale running SyncRun after {run_timeout}s; remaining events queued."
            )
        else:
            run.events_processed = processed_count
            run.events_dead_lettered = dlq_count
            run.events_failed = dlq_count
            run.completed_at = now
            if dlq_count > 0 and (processed_count > 0 or awaiting_review_count > 0):
                run.status = "partial_failure"
            elif dlq_count > 0 or run.events_failed > 0 or not run_events:
                run.status = "failed"
                if not run.error_message:
                    run.error_message = (
                        f"Recovered stale {prev_status} SyncRun after {run_timeout}s timeout."
                    )
            else:
                run.status = "completed"

        runs_recovered += 1
        record_audit_event(
            db,
            organization_id=run.organization_id,
            actor_user_id=None,
            connection_id=run.connection_id,
            sync_run_id=run.id,
            correlation_id=run.correlation_id,
            operation="sync.run.recover",
            result="success",
            error_category="stale_run_timeout",
            message=f"Recovered stale {prev_status} SyncRun into '{run.status}'.",
            details={
                "previous_status": prev_status,
                "new_status": run.status,
                "active_events": active_count,
                "processed_events": processed_count,
                "dead_lettered_events": dlq_count,
                "timeout_seconds": run_timeout,
            },
        )

    if events_recovered or events_dead_lettered or runs_recovered:
        db.commit()

    return {
        "events_recovered": events_recovered,
        "events_dead_lettered": events_dead_lettered,
        "runs_recovered": runs_recovered,
    }


def schedule_due_retries(db: Session, *, limit: int = 50) -> int:
    """Enqueue due retrying SyncEvents into the transactional outbox without bypassing RabbitMQ."""
    now = utcnow()
    due_events = (
        db.execute(
            select(SyncEvent)
            .where(
                SyncEvent.status == "retrying",
                SyncEvent.next_retry_at.is_not(None),
                SyncEvent.next_retry_at <= now,
            )
            .order_by(SyncEvent.next_retry_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        .scalars()
        .all()
    )

    enqueued = 0
    for ev in due_events:
        if ev.attempt_count >= ev.max_attempts:
            ev.status = "dead_lettered"
            ev.next_retry_at = None
            db.flush()
            _reconcile_sync_run(db, organization_id=ev.organization_id, sync_run_id=ev.sync_run_id)
            record_audit_event(
                db,
                organization_id=ev.organization_id,
                actor_user_id=None,
                connection_id=ev.connection_id,
                sync_run_id=ev.sync_run_id,
                event_id=ev.id,
                correlation_id=ev.correlation_id,
                operation="sync.event.retry_exhausted",
                result="failure",
                error_category=ev.last_error_category or "retry_exhausted",
                message="Dead-lettered SyncEvent with exhausted max_attempts.",
            )
            continue

        ev.status = "pending"
        ev.next_retry_at = None
        db.add(
            OutboxEvent(
                organization_id=ev.organization_id,
                aggregate_type="sync_event",
                aggregate_id=ev.id,
                event_type="sync.event.process",
                payload={
                    "type": "sync.event.process",
                    "organization_id": str(ev.organization_id),
                    "connection_id": str(ev.connection_id),
                    "sync_event_id": str(ev.id),
                    "correlation_id": ev.correlation_id,
                },
                correlation_id=ev.correlation_id,
            )
        )
        enqueued += 1

    if due_events:
        db.commit()
    return enqueued


def run_scheduled_polling(db: Session, *, limit: int = 20) -> dict[str, int]:
    """Poll due SyncCheckpoints for active, healthy connections with polling support."""
    now = utcnow()
    due_ids = (
        db.execute(
            select(SyncCheckpoint.id)
            .where(
                SyncCheckpoint.next_poll_at.is_not(None),
                SyncCheckpoint.next_poll_at <= now,
            )
            .order_by(SyncCheckpoint.next_poll_at.asc())
            .limit(limit)
        )
        .scalars()
        .all()
    )

    scheduled = 0
    skipped = 0
    failed = 0

    for cp_id in due_ids:
        cp = db.execute(
            select(SyncCheckpoint)
            .where(
                SyncCheckpoint.id == cp_id,
                SyncCheckpoint.next_poll_at.is_not(None),
                SyncCheckpoint.next_poll_at <= utcnow(),
            )
            .with_for_update(skip_locked=True)
        ).scalar_one_or_none()
        if cp is None:
            skipped += 1
            continue

        conn = db.execute(
            select(IntegrationConnection).where(
                IntegrationConnection.id == cp.connection_id,
                IntegrationConnection.organization_id == cp.organization_id,
            )
        ).scalar_one_or_none()
        if conn is None or conn.status != "active" or conn.health_status != "healthy":
            db.commit()
            skipped += 1
            continue

        manifest = db.execute(
            select(ConnectorManifest).where(ConnectorManifest.id == conn.connector_manifest_id)
        ).scalar_one_or_none()
        if (
            manifest is None
            or manifest.status != "active"
            or not bool((manifest.polling_capabilities or {}).get("supported"))
        ):
            db.commit()
            skipped += 1
            continue

        active_def = db.execute(
            select(IntegrationDefinition).where(
                IntegrationDefinition.connection_id == conn.id,
                IntegrationDefinition.organization_id == conn.organization_id,
                IntegrationDefinition.status == "active",
            )
        ).scalar_one_or_none()
        if active_def is None:
            db.commit()
            skipped += 1
            continue

        op_name = _resolve_poll_operation_name(active_def.resources, cp.external_resource)
        if not op_name:
            db.commit()
            skipped += 1
            continue

        overlapping = db.execute(
            select(SyncRun.id).where(
                SyncRun.organization_id == cp.organization_id,
                SyncRun.connection_id == conn.id,
                SyncRun.external_resource == cp.external_resource,
                SyncRun.status.in_(("running", "queued")),
            )
        ).first()
        if overlapping is not None:
            db.commit()
            skipped += 1
            continue

        min_interval = int((manifest.polling_capabilities or {}).get("min_interval_seconds") or 10)
        rpm_floor = max(1, int(60 / max(conn.rate_limit_rpm, 1))) if conn.rate_limit_rpm else 1
        effective_interval = max(cp.poll_interval_seconds, min_interval, rpm_floor)

        scheduler_ctx = TenantContext(
            user_id=None,
            email="scheduler@rch.internal",
            organization_id=cp.organization_id,
            role=MemberRole.OPERATOR,
            correlation_id=get_correlation_id(),
        )
        try:
            trigger_sync_run(
                db,
                scheduler_ctx,
                TriggerSyncRequest(
                    connection_id=conn.id,
                    mode=SyncMode.SCHEDULED_POLL,
                    resource_operation_name=op_name,
                    external_resource=cp.external_resource,
                    canonical_entity_type=cp.canonical_entity_type,
                    process_immediately=False,
                    max_attempts=conn.max_retries,
                ),
            )
            cp_refreshed = db.execute(
                select(SyncCheckpoint).where(SyncCheckpoint.id == cp.id)
            ).scalar_one_or_none()
            if cp_refreshed is not None:
                cp_refreshed.next_poll_at = utcnow() + timedelta(seconds=effective_interval)
                db.commit()
            scheduled += 1
        except Exception as exc:
            logger.warning(
                "Scheduled poll failed for connection=%s resource=%s: %s",
                conn.id,
                cp.external_resource,
                exc,
            )
            cp_refreshed = db.execute(
                select(SyncCheckpoint).where(SyncCheckpoint.id == cp.id)
            ).scalar_one_or_none()
            if cp_refreshed is not None:
                now_err = utcnow()
                cp_refreshed.last_polled_at = now_err
                cp_refreshed.next_poll_at = now_err + timedelta(seconds=effective_interval)
                db.commit()
            failed += 1

    return {"checkpoints_polled": scheduled, "checkpoints_skipped": skipped, "checkpoints_failed": failed}


def get_sync_observability_summary(
    db: Session, *, organization_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """Compute operational sync visibility from existing SyncRun, SyncEvent, SyncCheckpoint, and AuditEvent tables."""
    run_filters = [SyncRun.organization_id == organization_id] if organization_id else []
    ev_filters = [SyncEvent.organization_id == organization_id] if organization_id else []
    cp_filters = [SyncCheckpoint.organization_id == organization_id] if organization_id else []
    audit_filters = [AuditEvent.organization_id == organization_id] if organization_id else []

    last_successful_sync_at = db.execute(
        select(func.max(SyncRun.completed_at)).where(
            *run_filters, SyncRun.status.in_(("completed", "partial_failure"))
        )
    ).scalar_one_or_none()
    last_attempted_sync_at = db.execute(
        select(func.max(SyncRun.started_at)).where(*run_filters)
    ).scalar_one_or_none()
    next_scheduled_sync_at = db.execute(
        select(func.min(SyncCheckpoint.next_poll_at))
        .join(IntegrationConnection, IntegrationConnection.id == SyncCheckpoint.connection_id)
        .where(
            *cp_filters,
            SyncCheckpoint.next_poll_at.is_not(None),
            IntegrationConnection.status == "active",
            IntegrationConnection.health_status == "healthy",
        )
    ).scalar_one_or_none()
    failed_sync_count = (
        db.execute(
            select(func.count()).select_from(SyncEvent).where(*ev_filters, SyncEvent.status == "dead_lettered")
        ).scalar_one()
        + db.execute(
            select(func.count()).select_from(SyncRun).where(*run_filters, SyncRun.status == "failed")
        ).scalar_one()
    )
    retry_count = db.execute(
        select(func.count()).select_from(SyncEvent).where(*ev_filters, SyncEvent.status == "retrying")
    ).scalar_one()
    recovery_count = db.execute(
        select(func.count())
        .select_from(AuditEvent)
        .where(*audit_filters, AuditEvent.operation.in_(("sync.event.recover", "sync.run.recover")))
    ).scalar_one()

    return {
        "last_successful_sync_at": last_successful_sync_at,
        "last_attempted_sync_at": last_attempted_sync_at,
        "next_scheduled_sync_at": next_scheduled_sync_at,
        "failed_sync_count": int(failed_sync_count),
        "retry_count": int(retry_count),
        "recovery_count": int(recovery_count),
    }


def get_webhook_observability_summary(
    db: Session, *, organization_id: uuid.UUID
) -> dict[str, Any]:
    """Compute Phase 3D webhook metrics and subscription health from AuditEvent, SyncEvent, OutboxEvent, and connections."""
    accepted = int(
        db.execute(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.organization_id == organization_id,
                AuditEvent.operation == "sync.webhook.accepted",
            )
        ).scalar_one()
    )
    duplicates = int(
        db.execute(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.organization_id == organization_id,
                AuditEvent.operation == "sync.webhook.deduplicated",
            )
        ).scalar_one()
    )
    rejected_events = (
        db.execute(
            select(AuditEvent).where(
                AuditEvent.organization_id == organization_id,
                AuditEvent.operation.in_(("sync.webhook.rejected", "sync.webhook.verify")),
                AuditEvent.result == "failure",
            )
        )
        .scalars()
        .all()
    )
    invalid_signatures = sum(
        1 for a in rejected_events if (a.details or {}).get("code") in ("invalid_webhook_signature", "missing_webhook_signature")
    )
    expired_requests = sum(
        1 for a in rejected_events if (a.details or {}).get("code") == "webhook_timestamp_expired"
    )
    replay_attempts = sum(
        1 for a in rejected_events if (a.details or {}).get("code") == "webhook_replay_detected"
    )
    unsupported_events = sum(
        1 for a in rejected_events if (a.details or {}).get("code") == "unsupported_webhook_event_type"
    )
    outbox_failures = int(
        db.execute(
            select(func.count())
            .select_from(OutboxEvent)
            .where(
                OutboxEvent.organization_id == organization_id,
                OutboxEvent.status == "failed",
            )
        ).scalar_one()
    )
    processing_failures = int(
        db.execute(
            select(func.count())
            .select_from(SyncEvent)
            .where(
                SyncEvent.organization_id == organization_id,
                SyncEvent.source_mode == "webhook",
                SyncEvent.status == "dead_lettered",
            )
        ).scalar_one()
    )
    conns = (
        db.execute(
            select(IntegrationConnection).where(
                IntegrationConnection.organization_id == organization_id
            )
        )
        .scalars()
        .all()
    )
    subscription_health = [
        {
            "connection_id": str(c.id),
            "status": c.status,
            "secret_configured": bool((c.extra_config or {}).get("webhook_secret_encrypted")),
            "active_subscriptions": len(
                [s for s in ((c.extra_config or {}).get("webhook_subscriptions") or []) if s.get("status") == "active"]
            ),
            "last_webhook_received_at": (c.extra_config or {}).get("last_webhook_received_at"),
        }
        for c in conns
    ]
    return {
        "total_received": accepted + duplicates + len(rejected_events),
        "accepted": accepted,
        "rejected": len(rejected_events),
        "invalid_signatures": invalid_signatures,
        "expired_requests": expired_requests,
        "replay_attempts": replay_attempts,
        "duplicate_deliveries": duplicates,
        "unsupported_events": unsupported_events,
        "outbox_publishing_failures": outbox_failures,
        "processing_failures": processing_failures,
        "subscription_health": subscription_health,
    }
