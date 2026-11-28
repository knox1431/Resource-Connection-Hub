from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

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
