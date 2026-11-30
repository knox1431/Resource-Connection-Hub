from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.database import utcnow
from app.core.errors import NotFoundError
from app.core.security import TenantContext
from app.core.telemetry import get_correlation_id
from app.modules.audit.service import record_audit_event
from app.modules.canonical_model.models import ExternalRecordLink
from app.modules.canonical_model.service import ENTITY_MODEL_MAP, _serialize_model
from app.modules.governance.models import DataAccessLog, DataGovernancePolicy
from app.modules.governance.schemas import (
    GovernancePolicyResponse,
    GovernedDeleteRequest,
    GovernedExportRequest,
    UpsertGovernancePolicyRequest,
)

ENTITY_TYPE_TO_SLUG = {etype: slug for slug, (_cls, etype) in ENTITY_MODEL_MAP.items()}


def _to_resp(p: DataGovernancePolicy) -> GovernancePolicyResponse:
    return GovernancePolicyResponse(
        id=p.id,
        organization_id=p.organization_id,
        entity_type=p.entity_type,
        field_sync_policies=p.field_sync_policies,
        sensitive_field_exclusions=p.sensitive_field_exclusions,
        retention_days=p.retention_days,
        audit_retention_days=p.audit_retention_days,
        ai_processing_authorized=p.ai_processing_authorized,
        ai_allowed_purposes=p.ai_allowed_purposes,
        updated_at=p.updated_at,
    )


def upsert_policy(
    db: Session, ctx: TenantContext, payload: UpsertGovernancePolicyRequest
) -> GovernancePolicyResponse:
    existing = db.execute(
        select(DataGovernancePolicy).where(
            DataGovernancePolicy.organization_id == ctx.organization_id,
            DataGovernancePolicy.entity_type == payload.entity_type,
        )
    ).scalar_one_or_none()
    if existing is None:
        existing = DataGovernancePolicy(
            organization_id=ctx.organization_id,
            entity_type=payload.entity_type,
            field_sync_policies=payload.field_sync_policies,
            sensitive_field_exclusions=payload.sensitive_field_exclusions,
            retention_days=payload.retention_days,
            audit_retention_days=payload.audit_retention_days,
            ai_processing_authorized=payload.ai_processing_authorized,
            ai_allowed_purposes=payload.ai_allowed_purposes if payload.ai_processing_authorized else [],
        )
        db.add(existing)
    else:
        existing.field_sync_policies = payload.field_sync_policies
        existing.sensitive_field_exclusions = payload.sensitive_field_exclusions
        existing.retention_days = payload.retention_days
        existing.audit_retention_days = payload.audit_retention_days
        existing.ai_processing_authorized = payload.ai_processing_authorized
        existing.ai_allowed_purposes = (
            payload.ai_allowed_purposes if payload.ai_processing_authorized else []
        )
    db.flush()

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        operation="governance.policy.upsert",
        result="success",
        message=f"Updated data governance policy for '{payload.entity_type}'.",
        details={
            "entity_type": payload.entity_type,
            "sensitive_field_exclusions": payload.sensitive_field_exclusions,
            "retention_days": payload.retention_days,
            "ai_processing_authorized": payload.ai_processing_authorized,
        },
    )
    db.commit()
    db.refresh(existing)
    return _to_resp(existing)


def list_policies(db: Session, ctx: TenantContext) -> list[GovernancePolicyResponse]:
    rows = (
        db.execute(
            select(DataGovernancePolicy)
            .where(DataGovernancePolicy.organization_id == ctx.organization_id)
            .order_by(DataGovernancePolicy.entity_type.asc())
        )
        .scalars()
        .all()
    )
    return [_to_resp(r) for r in rows]


def export_entity_data(
    db: Session, ctx: TenantContext, payload: GovernedExportRequest
) -> dict[str, Any]:
    slug = ENTITY_TYPE_TO_SLUG.get(payload.entity_type)
    if not slug:
        raise NotFoundError("GovernedEntityType", payload.entity_type)
    model_cls, entity_type = ENTITY_MODEL_MAP[slug]
    pol = db.execute(
        select(DataGovernancePolicy).where(
            DataGovernancePolicy.organization_id == ctx.organization_id,
            DataGovernancePolicy.entity_type == entity_type,
        )
    ).scalar_one_or_none()
    exclusions = set(pol.sensitive_field_exclusions) if pol else set()

    rows = (
        db.execute(select(model_cls).where(model_cls.organization_id == ctx.organization_id))
        .scalars()
        .all()
    )
    records = [_serialize_model(r, exclusions) for r in rows]

    access_log = DataAccessLog(
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        action="export",
        entity_type=entity_type,
        record_count=len(records),
        purpose=payload.purpose,
        correlation_id=get_correlation_id(),
    )
    db.add(access_log)
    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        operation="governance.data.export",
        result="success",
        message=f"Exported {len(records)} '{entity_type}' records for purpose '{payload.purpose}'.",
        details={"excluded_fields": sorted(exclusions), "record_count": len(records)},
    )
    db.commit()
    return {
        "entity_type": entity_type,
        "excluded_fields": sorted(exclusions),
        "record_count": len(records),
        "records": records,
    }


def delete_governed_entity(
    db: Session, ctx: TenantContext, payload: GovernedDeleteRequest
) -> dict[str, Any]:
    slug = ENTITY_TYPE_TO_SLUG.get(payload.entity_type)
    if not slug:
        raise NotFoundError("GovernedEntityType", payload.entity_type)
    model_cls, entity_type = ENTITY_MODEL_MAP[slug]
    row = db.execute(
        select(model_cls).where(
            model_cls.id == payload.entity_id,
            model_cls.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError(entity_type, payload.entity_id)

    db.delete(row)
    db.execute(
        delete(ExternalRecordLink).where(
            ExternalRecordLink.organization_id == ctx.organization_id,
            ExternalRecordLink.canonical_entity_type == entity_type,
            ExternalRecordLink.canonical_entity_id == payload.entity_id,
        )
    )
    db.add(
        DataAccessLog(
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            action="delete",
            entity_type=entity_type,
            record_count=1,
            purpose=payload.reason,
            correlation_id=get_correlation_id(),
        )
    )
    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        operation="governance.data.delete",
        result="success",
        message=f"Deleted '{entity_type}' record {payload.entity_id} (reason: {payload.reason}).",
        details={"entity_type": entity_type, "entity_id": str(payload.entity_id)},
    )
    db.commit()
    return {"deleted": True, "entity_type": entity_type, "entity_id": str(payload.entity_id)}


def _deletion_to_resp(row: Any, org_name: str | None = None) -> dict[str, Any]:
    return {
        "id": row.id,
        "ticket_reference": row.ticket_reference,
        "organization_id": row.organization_id,
        "organization_name": org_name,
        "requested_by_user_id": row.requested_by_user_id,
        "scope_type": row.scope_type,
        "entity_type": row.entity_type,
        "entity_id": row.entity_id,
        "connection_id": row.connection_id,
        "reason": row.reason,
        "status": row.status,
        "reviewed_by_user_id": row.reviewed_by_user_id,
        "review_notes": row.review_notes,
        "execution_summary": row.execution_summary,
        "error_message": row.error_message,
        "reviewed_at": row.reviewed_at,
        "resolved_at": row.resolved_at,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def create_deletion_request(
    db: Session,
    ctx: TenantContext,
    payload: Any,
) -> dict[str, Any]:
    import secrets
    from app.core.errors import RCHError
    from app.modules.governance.models import DeletionRequest
    from app.modules.identity.models import Organization
    from app.modules.integration_engine.models import IntegrationConnection

    if payload.scope_type == "entity":
        if not payload.entity_type or not payload.entity_id:
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="deletion_target_required",
                message="entity_type and entity_id are required for entity deletion scope.",
            )
        if payload.entity_type not in ENTITY_TYPE_TO_SLUG:
            raise NotFoundError("GovernedEntityType", payload.entity_type)
    elif payload.scope_type == "connection":
        if not payload.connection_id:
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="deletion_connection_required",
                message="connection_id is required for connection deletion scope.",
            )
        conn = db.execute(
            select(IntegrationConnection).where(
                IntegrationConnection.id == payload.connection_id,
                IntegrationConnection.organization_id == ctx.organization_id,
            )
        ).scalar_one_or_none()
        if conn is None:
            raise NotFoundError("IntegrationConnection", payload.connection_id)

    ticket_ref = f"DEL-{utcnow().strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"
    row = DeletionRequest(
        ticket_reference=ticket_ref,
        organization_id=ctx.organization_id,
        requested_by_user_id=ctx.user_id,
        scope_type=payload.scope_type,
        entity_type=payload.entity_type,
        entity_id=payload.entity_id,
        connection_id=payload.connection_id,
        reason=payload.reason,
        status="pending",
    )
    db.add(row)
    db.flush()
    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=payload.connection_id,
        operation="governance.deletion_request.submitted",
        result="success",
        message=f"Submitted deletion ticket {ticket_ref} (scope={payload.scope_type}).",
        details={"ticket_id": str(row.id), "ticket_reference": ticket_ref, "scope_type": payload.scope_type},
    )
    db.commit()
    db.refresh(row)
    org = db.get(Organization, ctx.organization_id)
    return _deletion_to_resp(row, org.name if org else None)


def list_tenant_deletion_requests(db: Session, ctx: TenantContext) -> list[dict[str, Any]]:
    from app.modules.governance.models import DeletionRequest
    from app.modules.identity.models import Organization

    org = db.get(Organization, ctx.organization_id)
    org_name = org.name if org else None
    rows = (
        db.execute(
            select(DeletionRequest)
            .where(DeletionRequest.organization_id == ctx.organization_id)
            .order_by(DeletionRequest.created_at.desc())
        )
        .scalars()
        .all()
    )
    return [_deletion_to_resp(r, org_name) for r in rows]


def get_tenant_deletion_request(
    db: Session, ctx: TenantContext, ticket_id: uuid.UUID
) -> dict[str, Any]:
    from app.modules.governance.models import DeletionRequest
    from app.modules.identity.models import Organization

    row = db.execute(
        select(DeletionRequest).where(
            DeletionRequest.id == ticket_id,
            DeletionRequest.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError("DeletionRequest", ticket_id)
    org = db.get(Organization, ctx.organization_id)
    return _deletion_to_resp(row, org.name if org else None)


def list_all_deletion_requests(
    db: Session,
    *,
    organization_id: uuid.UUID | None = None,
    status_filter: str | None = None,
) -> list[dict[str, Any]]:
    from app.modules.governance.models import DeletionRequest
    from app.modules.identity.models import Organization

    stmt = (
        select(DeletionRequest, Organization.name)
        .outerjoin(Organization, Organization.id == DeletionRequest.organization_id)
        .order_by(DeletionRequest.created_at.desc())
    )
    if organization_id is not None:
        stmt = stmt.where(DeletionRequest.organization_id == organization_id)
    if status_filter:
        stmt = stmt.where(DeletionRequest.status == status_filter)
    rows = db.execute(stmt).all()
    return [_deletion_to_resp(r, org_name) for r, org_name in rows]


def get_deletion_request_admin(db: Session, ticket_id: uuid.UUID) -> dict[str, Any]:
    from app.modules.governance.models import DeletionRequest
    from app.modules.identity.models import Organization

    row = db.get(DeletionRequest, ticket_id)
    if row is None:
        raise NotFoundError("DeletionRequest", ticket_id)
    org = db.get(Organization, row.organization_id)
    return _deletion_to_resp(row, org.name if org else None)


def _execute_scoped_deletion(db: Session, ticket: Any) -> dict[str, Any]:
    from app.core.messaging import get_redis_client
    from app.modules.auth_manager.models import ConnectionCredential
    from app.modules.canonical_model.models import (
        Contact,
        Customer,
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
    from app.modules.capability_discovery.models import DiscoveredCapability
    from app.modules.integration_engine.models import IntegrationConnection, IntegrationDefinition
    from app.modules.mapping_engine.models import FieldMapping
    from app.modules.ownership.models import OwnershipConflict
    from app.modules.sync_engine.models import SyncCheckpoint, SyncEvent, SyncRun

    org_id = ticket.organization_id
    canonical_deleted = 0
    links_deleted = 0
    sync_events_deleted = 0
    credentials_deleted = 0
    mappings_deleted = 0
    caches_cleared = 0

    if ticket.scope_type == "entity":
        slug = ENTITY_TYPE_TO_SLUG.get(ticket.entity_type or "")
        if not slug:
            raise NotFoundError("GovernedEntityType", ticket.entity_type or "")
        model_cls, entity_type = ENTITY_MODEL_MAP[slug]
        row = db.execute(
            select(model_cls).where(
                model_cls.id == ticket.entity_id,
                model_cls.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if row is not None:
            db.delete(row)
            db.flush()
            canonical_deleted = 1
        ext_links_before = db.execute(
            select(ExternalRecordLink.external_record_id).where(
                ExternalRecordLink.organization_id == org_id,
                ExternalRecordLink.canonical_entity_type == entity_type,
                ExternalRecordLink.canonical_entity_id == ticket.entity_id,
            )
        ).scalars().all()
        res_links = db.execute(
            delete(ExternalRecordLink).where(
                ExternalRecordLink.organization_id == org_id,
                ExternalRecordLink.canonical_entity_type == entity_type,
                ExternalRecordLink.canonical_entity_id == ticket.entity_id,
            )
        )
        links_deleted = int(res_links.rowcount or 0)

    elif ticket.scope_type == "connection":
        conn_id = ticket.connection_id
        # Delete ExternalRecordLinks for this connection
        res_links = db.execute(
            delete(ExternalRecordLink).where(
                ExternalRecordLink.organization_id == org_id,
                ExternalRecordLink.connection_id == conn_id,
            )
        )
        links_deleted = int(res_links.rowcount or 0)
        # Delete pending/retrying/dead_lettered SyncEvents and SyncCheckpoints for this connection
        res_events = db.execute(
            delete(SyncEvent).where(
                SyncEvent.organization_id == org_id,
                SyncEvent.connection_id == conn_id,
            )
        )
        sync_events_deleted = int(res_events.rowcount or 0)
        db.execute(
            delete(SyncCheckpoint).where(
                SyncCheckpoint.organization_id == org_id,
                SyncCheckpoint.connection_id == conn_id,
            )
        )
        db.execute(
            delete(SyncRun).where(
                SyncRun.organization_id == org_id,
                SyncRun.connection_id == conn_id,
            )
        )
        res_maps = db.execute(
            delete(FieldMapping).where(
                FieldMapping.organization_id == org_id,
                FieldMapping.connection_id == conn_id,
            )
        )
        mappings_deleted = int(res_maps.rowcount or 0)
        db.execute(
            delete(DiscoveredCapability).where(
                DiscoveredCapability.organization_id == org_id,
                DiscoveredCapability.connection_id == conn_id,
            )
        )
        db.execute(
            delete(IntegrationDefinition).where(
                IntegrationDefinition.organization_id == org_id,
                IntegrationDefinition.connection_id == conn_id,
            )
        )
        res_creds = db.execute(
            delete(ConnectionCredential).where(
                ConnectionCredential.organization_id == org_id,
                ConnectionCredential.connection_id == conn_id,
            )
        )
        credentials_deleted = int(res_creds.rowcount or 0)
        conn_row = db.execute(
            select(IntegrationConnection).where(
                IntegrationConnection.id == conn_id,
                IntegrationConnection.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if conn_row is not None:
            db.delete(conn_row)
            db.flush()
        try:
            rclient = get_redis_client()
            for k in rclient.scan_iter(match=f"rch:ratelimit:{conn_id}:*"):
                rclient.delete(k)
                caches_cleared += 1
        except Exception:
            pass

    elif ticket.scope_type == "tenant_canonical_data":
        # Strict dependency order deletion within organization_id ONLY
        for model in (
            GoodsReceiptLine,
            GoodsReceipt,
            PurchaseOrderLine,
            PurchaseOrderReference,
            PurchaseRequestLine,
            PurchaseRequest,
            StockMovement,
            Reservation,
            InventoryBalance,
            SalesOrderLine,
            SalesOrder,
            Vendor,
            Contact,
            Product,
            InventoryLocation,
            Customer,
        ):
            r = db.execute(delete(model).where(model.organization_id == org_id))
            canonical_deleted += int(r.rowcount or 0)

        res_links = db.execute(
            delete(ExternalRecordLink).where(ExternalRecordLink.organization_id == org_id)
        )
        links_deleted = int(res_links.rowcount or 0)
        db.execute(delete(OwnershipConflict).where(OwnershipConflict.organization_id == org_id))
        res_events = db.execute(
            delete(SyncEvent).where(
                SyncEvent.organization_id == org_id,
                SyncEvent.status.in_(["pending", "retrying", "dead_lettered"]),
            )
        )
        sync_events_deleted = int(res_events.rowcount or 0)

    from app.modules.governance.models import (
        DeletionTombstone,
        HistoricalBusinessEvent,
        InventorySnapshot,
    )

    historical_deleted = 0
    if ticket.scope_type == "entity" and ticket.entity_id:
        for ext_id in ext_links_before:
            db.add(
                DeletionTombstone(
                    organization_id=org_id,
                    canonical_entity_type=ticket.entity_type or "",
                    canonical_entity_id=ticket.entity_id,
                    external_record_id=ext_id,
                    ticket_reference=ticket.ticket_reference,
                )
            )
        db.add(
            DeletionTombstone(
                organization_id=org_id,
                canonical_entity_type=ticket.entity_type or "",
                canonical_entity_id=ticket.entity_id,
                ticket_reference=ticket.ticket_reference,
            )
        )
        r_hist = db.execute(
            delete(HistoricalBusinessEvent).where(
                HistoricalBusinessEvent.organization_id == org_id,
                HistoricalBusinessEvent.canonical_entity_id == ticket.entity_id,
            )
        )
        historical_deleted += int(r_hist.rowcount or 0)
    elif ticket.scope_type == "connection" and ticket.connection_id:
        r_hist = db.execute(
            delete(HistoricalBusinessEvent).where(
                HistoricalBusinessEvent.organization_id == org_id,
                HistoricalBusinessEvent.source_connection_id == ticket.connection_id,
            )
        )
        r_snap = db.execute(
            delete(InventorySnapshot).where(
                InventorySnapshot.organization_id == org_id,
                InventorySnapshot.source_connection_id == ticket.connection_id,
            )
        )
        historical_deleted += int(r_hist.rowcount or 0) + int(r_snap.rowcount or 0)
    elif ticket.scope_type == "tenant_canonical_data":
        r_hist = db.execute(
            delete(HistoricalBusinessEvent).where(HistoricalBusinessEvent.organization_id == org_id)
        )
        r_snap = db.execute(
            delete(InventorySnapshot).where(InventorySnapshot.organization_id == org_id)
        )
        historical_deleted += int(r_hist.rowcount or 0) + int(r_snap.rowcount or 0)

    return {
        "scope_type": ticket.scope_type,
        "canonical_records_deleted": canonical_deleted,
        "historical_records_deleted": historical_deleted,
        "external_links_deleted": links_deleted,
        "sync_events_deleted": sync_events_deleted,
        "credentials_deleted": credentials_deleted,
        "mappings_deleted": mappings_deleted,
        "caches_cleared": caches_cleared,
        "audit_evidence_preserved": True,
        "backup_retention_note": "Backup snapshots follow configured retention policy; physical backup media is not purged synchronously.",
    }


def approve_and_execute_deletion_request(
    db: Session,
    ctx: Any,
    ticket_id: uuid.UUID,
    *,
    review_notes: str | None = None,
    is_retry: bool = False,
) -> dict[str, Any]:
    from app.core.errors import RCHError
    from app.modules.governance.models import DeletionRequest
    from app.modules.identity.models import Organization

    ticket = db.execute(
        select(DeletionRequest)
        .where(DeletionRequest.id == ticket_id)
        .with_for_update()
    ).scalar_one_or_none()
    if ticket is None:
        raise NotFoundError("DeletionRequest", ticket_id)

    expected_status = "failed" if is_retry else "pending"
    if ticket.status != expected_status:
        raise RCHError(
            status_code=409,
            error_category="conflict_error",
            code="invalid_deletion_ticket_state",
            message=f"Deletion ticket '{ticket.ticket_reference}' is in status '{ticket.status}', expected '{expected_status}'.",
        )

    now = utcnow()
    if not is_retry:
        ticket.reviewed_by_user_id = ctx.user_id
        ticket.review_notes = review_notes
        ticket.reviewed_at = now
    ticket.status = "executing"
    db.flush()

    try:
        with db.begin_nested():
            summary = _execute_scoped_deletion(db, ticket)
        ticket.status = "resolved"
        ticket.execution_summary = summary
        ticket.error_message = None
        ticket.resolved_at = utcnow()
        db.add(
            DataAccessLog(
                organization_id=ticket.organization_id,
                actor_user_id=ctx.user_id,
                action="delete",
                entity_type=ticket.entity_type or ticket.scope_type,
                record_count=int(summary.get("canonical_records_deleted", 0))
                + int(summary.get("external_links_deleted", 0)),
                purpose=f"Deletion ticket {ticket.ticket_reference}: {ticket.reason}",
                correlation_id=ctx.correlation_id,
            )
        )
        record_audit_event(
            db,
            organization_id=ticket.organization_id,
            actor_user_id=ctx.user_id,
            correlation_id=ctx.correlation_id,
            operation="governance.deletion_request.resolved",
            result="success",
            message=f"Approved and resolved deletion ticket {ticket.ticket_reference} (scope={ticket.scope_type}).",
            details={"ticket_id": str(ticket.id), "ticket_reference": ticket.ticket_reference, **summary},
        )
    except Exception as exc:
        ticket.status = "failed"
        ticket.error_message = str(exc)[:500]
        record_audit_event(
            db,
            organization_id=ticket.organization_id,
            actor_user_id=ctx.user_id,
            correlation_id=ctx.correlation_id,
            operation="governance.deletion_request.failed",
            result="failure",
            error_category="execution_error",
            message=f"Deletion ticket {ticket.ticket_reference} failed: {ticket.error_message}",
            details={"ticket_id": str(ticket.id), "ticket_reference": ticket.ticket_reference},
        )

    db.commit()
    db.refresh(ticket)
    org = db.get(Organization, ticket.organization_id)
    return _deletion_to_resp(ticket, org.name if org else None)


def reject_deletion_request(
    db: Session,
    ctx: Any,
    ticket_id: uuid.UUID,
    *,
    reason: str,
) -> dict[str, Any]:
    from app.core.errors import RCHError
    from app.modules.governance.models import DeletionRequest
    from app.modules.identity.models import Organization

    ticket = db.execute(
        select(DeletionRequest)
        .where(DeletionRequest.id == ticket_id)
        .with_for_update()
    ).scalar_one_or_none()
    if ticket is None:
        raise NotFoundError("DeletionRequest", ticket_id)
    if ticket.status != "pending":
        raise RCHError(
            status_code=409,
            error_category="conflict_error",
            code="invalid_deletion_ticket_state",
            message=f"Deletion ticket '{ticket.ticket_reference}' is in status '{ticket.status}', expected 'pending'.",
        )

    now = utcnow()
    ticket.status = "rejected"
    ticket.reviewed_by_user_id = ctx.user_id
    ticket.review_notes = reason
    ticket.reviewed_at = now
    ticket.resolved_at = now
    record_audit_event(
        db,
        organization_id=ticket.organization_id,
        actor_user_id=ctx.user_id,
        correlation_id=ctx.correlation_id,
        operation="governance.deletion_request.rejected",
        result="success",
        message=f"Rejected deletion ticket {ticket.ticket_reference}: {reason}",
        details={"ticket_id": str(ticket.id), "ticket_reference": ticket.ticket_reference},
    )
    db.commit()
    db.refresh(ticket)
    org = db.get(Organization, ticket.organization_id)
    return _deletion_to_resp(ticket, org.name if org else None)
