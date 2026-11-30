from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
import re
import uuid
from typing import Any

from sqlalchemy import Boolean, DateTime, Integer, Numeric, String, Text, select
from sqlalchemy.orm import Session

from app.core.database import utcnow
from app.core.errors import NotFoundError, RCHError
from app.core.security import TenantContext
from app.modules.audit.service import record_audit_event
from app.modules.canonical_model.service import ENTITY_MODEL_MAP
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.ownership.models import OwnershipConflict, OwnershipPolicy
from app.modules.ownership.schemas import (
    EvaluateUpdateRequest,
    EvaluateUpdateResponse,
    OwnershipConflictResponse,
    OwnershipPolicyResponse,
    ResolveConflictRequest,
    UpsertOwnershipPolicyRequest,
)

# Fields that MUST NEVER be silently overwritten without authoritative ownership or manual approval.
PROTECTED_DOMAIN_FIELDS: dict[str, frozenset[str]] = {
    "inventory_balance": frozenset({"on_hand_qty", "reserved_qty", "available_qty"}),
    "sales_order": frozenset({"total_amount", "currency", "status"}),
    "sales_order_line": frozenset({"quantity", "unit_price"}),
    "purchase_request": frozenset({"status", "total_estimated_amount", "approved_by_user_id", "approved_at"}),
    "purchase_order_reference": frozenset({"status", "external_po_id", "currency", "total_amount", "approval_status"}),
    "purchase_order_line": frozenset({"quantity", "unit_price", "line_total"}),
    "goods_receipt": frozenset({"status", "received_at"}),
    "goods_receipt_line": frozenset({"received_quantity", "accepted_quantity", "rejected_quantity"}),
    "reservation": frozenset({"quantity", "status"}),
}


def is_protected_field(entity_type: str, field_name: str) -> bool:
    return field_name in PROTECTED_DOMAIN_FIELDS.get(entity_type, frozenset())


def _policy_to_resp(p: OwnershipPolicy) -> OwnershipPolicyResponse:
    return OwnershipPolicyResponse(
        id=p.id,
        organization_id=p.organization_id,
        entity_type=p.entity_type,
        field_name=p.field_name,
        strategy=p.strategy,
        authoritative_connection_id=p.authoritative_connection_id,
        priority_connection_ids=p.priority_connection_ids,
        merge_rule=p.merge_rule,
        require_reliable_timestamp=p.require_reliable_timestamp,
        block_silent_overwrite=p.block_silent_overwrite,
        updated_at=p.updated_at,
    )


def _conflict_to_resp(c: OwnershipConflict) -> OwnershipConflictResponse:
    return OwnershipConflictResponse(
        id=c.id,
        organization_id=c.organization_id,
        entity_type=c.entity_type,
        entity_id=c.entity_id,
        field_name=c.field_name,
        existing_value=c.existing_value,
        incoming_value=c.incoming_value,
        existing_source_connection_id=c.existing_source_connection_id,
        incoming_source_connection_id=c.incoming_source_connection_id,
        policy_strategy=c.policy_strategy,
        reason=c.reason,
        status=c.status,
        resolution_action=c.resolution_action,
        resolved_value=c.resolved_value,
        resolved_by_user_id=c.resolved_by_user_id,
        resolved_at=c.resolved_at,
        created_at=c.created_at,
    )


def _validate_tenant_connections(
    db: Session,
    organization_id: uuid.UUID,
    connection_ids: list[uuid.UUID],
) -> None:
    """Verify all referenced connection IDs belong to the caller's organization."""
    unique_ids = list(dict.fromkeys(connection_ids))
    if not unique_ids:
        return
    found = set(
        db.execute(
            select(IntegrationConnection.id).where(
                IntegrationConnection.organization_id == organization_id,
                IntegrationConnection.id.in_(unique_ids),
            )
        )
        .scalars()
        .all()
    )
    for cid in unique_ids:
        if cid not in found:
            raise NotFoundError("IntegrationConnection", cid)


def upsert_policy(
    db: Session, ctx: TenantContext, payload: UpsertOwnershipPolicyRequest
) -> OwnershipPolicyResponse:
    conn_refs: list[uuid.UUID] = []
    if payload.authoritative_connection_id is not None:
        conn_refs.append(payload.authoritative_connection_id)
    conn_refs.extend(payload.priority_connection_ids or [])
    _validate_tenant_connections(db, ctx.organization_id, conn_refs)

    existing = db.execute(
        select(OwnershipPolicy).where(
            OwnershipPolicy.organization_id == ctx.organization_id,
            OwnershipPolicy.entity_type == payload.entity_type,
            OwnershipPolicy.field_name == payload.field_name,
        )
    ).scalar_one_or_none()
    prio_strs = [str(cid) for cid in payload.priority_connection_ids]
    if existing is None:
        existing = OwnershipPolicy(
            organization_id=ctx.organization_id,
            entity_type=payload.entity_type,
            field_name=payload.field_name,
            strategy=payload.strategy.value,
            authoritative_connection_id=payload.authoritative_connection_id,
            priority_connection_ids=prio_strs,
            merge_rule=payload.merge_rule,
            require_reliable_timestamp=payload.require_reliable_timestamp,
            block_silent_overwrite=True if is_protected_field(payload.entity_type, payload.field_name) else payload.block_silent_overwrite,
        )
        db.add(existing)
    else:
        existing.strategy = payload.strategy.value
        existing.authoritative_connection_id = payload.authoritative_connection_id
        existing.priority_connection_ids = prio_strs
        existing.merge_rule = payload.merge_rule
        existing.require_reliable_timestamp = payload.require_reliable_timestamp
        existing.block_silent_overwrite = (
            True
            if is_protected_field(payload.entity_type, payload.field_name)
            else payload.block_silent_overwrite
        )
    db.flush()

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        operation="ownership.policy.upsert",
        result="success",
        message=f"Configured ownership policy for {payload.entity_type}.{payload.field_name} ({payload.strategy.value}).",
        details={
            "entity_type": payload.entity_type,
            "field_name": payload.field_name,
            "strategy": payload.strategy.value,
        },
    )
    db.commit()
    db.refresh(existing)
    return _policy_to_resp(existing)


def list_policies(db: Session, ctx: TenantContext) -> list[OwnershipPolicyResponse]:
    rows = (
        db.execute(
            select(OwnershipPolicy)
            .where(OwnershipPolicy.organization_id == ctx.organization_id)
            .order_by(OwnershipPolicy.entity_type.asc(), OwnershipPolicy.field_name.asc())
        )
        .scalars()
        .all()
    )
    return [_policy_to_resp(r) for r in rows]


def _resolve_effective_policy(
    db: Session, organization_id: uuid.UUID, entity_type: str, field_name: str
) -> OwnershipPolicy | None:
    field_pol = db.execute(
        select(OwnershipPolicy).where(
            OwnershipPolicy.organization_id == organization_id,
            OwnershipPolicy.entity_type == entity_type,
            OwnershipPolicy.field_name == field_name,
        )
    ).scalar_one_or_none()
    if field_pol is not None:
        return field_pol
    return db.execute(
        select(OwnershipPolicy).where(
            OwnershipPolicy.organization_id == organization_id,
            OwnershipPolicy.entity_type == entity_type,
            OwnershipPolicy.field_name == "*",
        )
    ).scalar_one_or_none()


def _queue_conflict(
    db: Session,
    *,
    organization_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    req: EvaluateUpdateRequest,
    strategy: str,
    reason: str,
    protected: bool,
    commit: bool = True,
) -> EvaluateUpdateResponse:
    # Deduplicate identical open conflicts (e.g. from retried or replayed sync events)
    existing_open = db.execute(
        select(OwnershipConflict).where(
            OwnershipConflict.organization_id == organization_id,
            OwnershipConflict.entity_type == req.entity_type,
            OwnershipConflict.entity_id == req.entity_id,
            OwnershipConflict.field_name == req.field_name,
            OwnershipConflict.status == "open",
        )
    ).scalars().all()
    for open_c in existing_open:
        if (
            open_c.incoming_value == req.incoming_value
            and open_c.incoming_source_connection_id == req.incoming_source_connection_id
        ):
            return EvaluateUpdateResponse(
                decision="conflict_queued",
                resulting_value=req.existing_value,
                conflict_id=open_c.id,
                protected_field=protected,
                reason=open_c.reason,
            )

    conflict = OwnershipConflict(
        organization_id=organization_id,
        entity_type=req.entity_type,
        entity_id=req.entity_id,
        field_name=req.field_name,
        existing_value=req.existing_value,
        incoming_value=req.incoming_value,
        existing_source_connection_id=req.existing_source_connection_id,
        incoming_source_connection_id=req.incoming_source_connection_id,
        policy_strategy=strategy,
        reason=reason,
        status="open",
    )
    db.add(conflict)
    db.flush()
    from app.modules.telegram.service import notify_tenant_event

    notify_tenant_event(
        db,
        organization_id=organization_id,
        category="workflow_conflict",
        title="Data Ownership Conflict Detected",
        message=f"Conflict on {req.entity_type}.{req.field_name} ({req.entity_id}): {reason}",
    )
    record_audit_event(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        connection_id=req.incoming_source_connection_id,
        operation="ownership.conflict.opened",
        result="pending",
        error_category="conflict_error",
        message=reason,
        details={
            "conflict_id": str(conflict.id),
            "entity_type": req.entity_type,
            "entity_id": req.entity_id,
            "field_name": req.field_name,
            "protected_field": protected,
        },
    )
    if commit:
        db.commit()
    else:
        db.flush()
    return EvaluateUpdateResponse(
        decision="conflict_queued",
        resulting_value=req.existing_value,
        conflict_id=conflict.id,
        protected_field=protected,
        reason=reason,
    )


def evaluate_field_update(
    db: Session,
    *,
    organization_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    req: EvaluateUpdateRequest,
    commit: bool = True,
) -> EvaluateUpdateResponse:
    protected = is_protected_field(req.entity_type, req.field_name)

    if req.existing_value == req.incoming_value:
        return EvaluateUpdateResponse(
            decision="keep_existing",
            resulting_value=req.existing_value,
            protected_field=protected,
            reason="Incoming value equals existing value; no conflict.",
        )

    policy = _resolve_effective_policy(db, organization_id, req.entity_type, req.field_name)

    # Hard safeguard: protected fields without an explicit authoritative source match NEVER silently overwrite!
    if policy is None:
        if protected and req.existing_value is not None:
            return _queue_conflict(
                db,
                organization_id=organization_id,
                actor_user_id=actor_user_id,
                req=req,
                strategy="manual_review",
                reason=(
                    f"Protected field '{req.entity_type}.{req.field_name}' cannot be silently overwritten "
                    f"without an authoritative ownership policy; queued for manual review."
                ),
                protected=True,
                commit=commit,
            )
        return EvaluateUpdateResponse(
            decision="apply_incoming",
            resulting_value=req.incoming_value,
            protected_field=protected,
            reason="No conflicting ownership policy configured for non-protected field.",
        )

    strategy = policy.strategy
    if strategy == "authoritative_source":
        if (
            req.incoming_source_connection_id is not None
            and policy.authoritative_connection_id == req.incoming_source_connection_id
        ):
            return EvaluateUpdateResponse(
                decision="apply_incoming",
                resulting_value=req.incoming_value,
                protected_field=protected,
                reason="Incoming update originates from the configured authoritative source.",
            )
        return _queue_conflict(
            db,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            req=req,
            strategy=strategy,
            reason=(
                f"Source-of-truth conflict on '{req.entity_type}.{req.field_name}': "
                f"incoming connection is not the authoritative source."
            ),
            protected=protected,
            commit=commit,
        )

    if strategy == "source_priority":
        prio = policy.priority_connection_ids
        in_str = str(req.incoming_source_connection_id) if req.incoming_source_connection_id else ""
        ex_str = str(req.existing_source_connection_id) if req.existing_source_connection_id else ""
        in_rank = prio.index(in_str) if in_str in prio else 9999
        ex_rank = prio.index(ex_str) if ex_str in prio else 9999

        if in_rank < ex_rank or (in_rank == ex_rank and in_rank == 0):
            return EvaluateUpdateResponse(
                decision="apply_incoming",
                resulting_value=req.incoming_value,
                protected_field=protected,
                reason=f"Incoming source priority rank ({in_rank}) supersedes existing ({ex_rank}).",
            )
        return _queue_conflict(
            db,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            req=req,
            strategy=strategy,
            reason=(
                f"Lower-priority source (rank {in_rank}) attempted to overwrite higher-priority source "
                f"(rank {ex_rank}) on '{req.entity_type}.{req.field_name}'."
            ),
            protected=protected,
            commit=commit,
        )

    if strategy == "safe_lww":
        # Never allow LWW to silently overwrite protected inventory/financial/order/procurement states
        if protected and req.existing_value is not None:
            return _queue_conflict(
                db,
                organization_id=organization_id,
                actor_user_id=actor_user_id,
                req=req,
                strategy=strategy,
                reason=(
                    f"Safe-LWW blocked from silently overwriting protected field "
                    f"'{req.entity_type}.{req.field_name}'; manual conflict review required."
                ),
                protected=True,
                commit=commit,
            )
        if not req.incoming_timestamp_reliable or req.incoming_updated_at is None or req.existing_updated_at is None:
            return _queue_conflict(
                db,
                organization_id=organization_id,
                actor_user_id=actor_user_id,
                req=req,
                strategy=strategy,
                reason="Safe-LWW requires reliable timestamps on both existing and incoming records.",
                protected=protected,
                commit=commit,
            )
        if req.incoming_updated_at > req.existing_updated_at:
            return EvaluateUpdateResponse(
                decision="apply_incoming",
                resulting_value=req.incoming_value,
                protected_field=protected,
                reason="Incoming reliable timestamp is newer than existing timestamp.",
            )
        return EvaluateUpdateResponse(
            decision="keep_existing",
            resulting_value=req.existing_value,
            protected_field=protected,
            reason="Existing timestamp is newer or equal; kept existing value.",
        )

    if strategy == "explicit_merge":
        if protected and req.existing_value is not None:
            return _queue_conflict(
                db,
                organization_id=organization_id,
                actor_user_id=actor_user_id,
                req=req,
                strategy=strategy,
                reason=f"Protected field '{req.entity_type}.{req.field_name}' requires manual review instead of auto-merge.",
                protected=True,
                commit=commit,
            )
        rule = policy.merge_rule
        if rule == "keep_existing":
            return EvaluateUpdateResponse(
                decision="keep_existing",
                resulting_value=req.existing_value,
                protected_field=protected,
                reason="Explicit merge rule 'keep_existing' applied.",
            )
        if rule == "prefer_non_null":
            val = req.incoming_value if req.incoming_value is not None else req.existing_value
            return EvaluateUpdateResponse(
                decision="apply_incoming" if val == req.incoming_value else "keep_existing",
                resulting_value=val,
                protected_field=protected,
                reason="Explicit merge rule 'prefer_non_null' applied.",
            )
        if rule == "max_numeric":
            merged = max(float(req.existing_value or 0), float(req.incoming_value or 0))
            return EvaluateUpdateResponse(
                decision="apply_incoming",
                resulting_value=merged,
                protected_field=protected,
                reason="Explicit merge rule 'max_numeric' applied.",
            )

    # manual_review fallback
    return _queue_conflict(
        db,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        req=req,
        strategy="manual_review",
        reason=f"Manual conflict review policy triggered for '{req.entity_type}.{req.field_name}'.",
        protected=protected,
        commit=commit,
    )


def list_conflicts(
    db: Session, ctx: TenantContext, *, status_filter: str | None = None
) -> list[OwnershipConflictResponse]:
    filters = [OwnershipConflict.organization_id == ctx.organization_id]
    if status_filter:
        filters.append(OwnershipConflict.status == status_filter)
    rows = (
        db.execute(
            select(OwnershipConflict)
            .where(*filters)
            .order_by(OwnershipConflict.created_at.desc())
        )
        .scalars()
        .all()
    )
    return [_conflict_to_resp(r) for r in rows]


_ENTITY_TYPE_TO_MODEL: dict[str, type[Any]] = {
    etype: model_cls for _slug, (model_cls, etype) in ENTITY_MODEL_MAP.items()
}

_IMMUTABLE_CANONICAL_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "organization_id",
        "created_at",
        "updated_at",
        "schema_version",
        "provenance",
        "extensions",
        "unknown_fields",
    }
)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _values_equivalent(a: Any, b: Any) -> bool:
    if a == b:
        return True
    try:
        if a is not None and b is not None and not isinstance(a, bool) and not isinstance(b, bool):
            return Decimal(str(a)) == Decimal(str(b))
    except (InvalidOperation, ValueError):
        pass
    return False


def _validate_and_coerce_field_value(
    model_cls: type[Any],
    field_name: str,
    raw_value: Any,
) -> Any:
    """Validate resolved_value strictly against the target SQLAlchemy column type and constraints."""
    col = model_cls.__table__.columns.get(field_name)
    if col is None or field_name in _IMMUTABLE_CANONICAL_FIELDS or col.foreign_keys:
        raise RCHError(
            status_code=422,
            error_category="validation_error",
            code="unsupported_conflict_field",
            message=f"Field '{field_name}' on '{model_cls.__name__}' cannot be mutated via conflict resolution.",
        )

    if raw_value is None:
        if not col.nullable:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_resolved_value",
                message=f"Field '{field_name}' on '{model_cls.__name__}' is non-nullable.",
            )
        return None

    col_type = col.type
    if isinstance(col_type, Numeric):
        if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float, Decimal, str)):
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_resolved_value",
                message=f"Field '{field_name}' requires a valid numeric value.",
            )
        try:
            val = Decimal(str(raw_value).strip()) if isinstance(raw_value, str) else Decimal(str(raw_value))
            if not val.is_finite():
                raise InvalidOperation("non-finite")
            return val
        except (InvalidOperation, ValueError) as exc:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_resolved_value",
                message=f"Field '{field_name}' requires a valid decimal number.",
            ) from exc

    if isinstance(col_type, Integer):
        if isinstance(raw_value, bool) or not isinstance(raw_value, int):
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_resolved_value",
                message=f"Field '{field_name}' requires an integer value.",
            )
        return raw_value

    if isinstance(col_type, Boolean):
        if not isinstance(raw_value, bool):
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_resolved_value",
                message=f"Field '{field_name}' requires a boolean value.",
            )
        return raw_value

    if isinstance(col_type, DateTime):
        if isinstance(raw_value, datetime):
            return raw_value
        if isinstance(raw_value, str):
            try:
                return datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise RCHError(
                    status_code=422,
                    error_category="validation_error",
                    code="invalid_resolved_value",
                    message=f"Field '{field_name}' requires a valid ISO-8601 datetime.",
                ) from exc
        raise RCHError(
            status_code=422,
            error_category="validation_error",
            code="invalid_resolved_value",
            message=f"Field '{field_name}' requires a valid ISO-8601 datetime.",
        )

    if isinstance(col_type, (String, Text)):
        if not isinstance(raw_value, str):
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_resolved_value",
                message=f"Field '{field_name}' requires a string value.",
            )
        max_len = getattr(col_type, "length", None)
        if max_len is not None and len(raw_value) > max_len:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_resolved_value",
                message=f"Field '{field_name}' exceeds maximum length of {max_len}.",
            )
        if field_name in ("email", "contact_email") and raw_value and not _EMAIL_RE.match(raw_value):
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_resolved_value",
                message=f"Field '{field_name}' must be a valid email address.",
            )
        return raw_value

    raise RCHError(
        status_code=422,
        error_category="validation_error",
        code="unsupported_conflict_field",
        message=f"Field '{field_name}' type is not supported for conflict resolution.",
    )


def resolve_conflict(
    db: Session,
    ctx: TenantContext,
    conflict_id: uuid.UUID,
    payload: ResolveConflictRequest,
) -> OwnershipConflictResponse:
    c = db.execute(
        select(OwnershipConflict)
        .where(
            OwnershipConflict.id == conflict_id,
            OwnershipConflict.organization_id == ctx.organization_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if c is None:
        raise NotFoundError("OwnershipConflict", conflict_id)

    if payload.resolution_action == "keep_existing":
        candidate_val = c.existing_value
    elif payload.resolution_action == "accept_incoming":
        candidate_val = c.incoming_value
    else:
        if payload.custom_value is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="custom_value_required",
                message="A non-null 'custom_value' is required when resolution_action is 'custom_value'.",
            )
        candidate_val = payload.custom_value

    if c.status == "resolved":
        if c.resolution_action == payload.resolution_action and _values_equivalent(
            c.resolved_value, candidate_val
        ):
            return _conflict_to_resp(c)
        raise RCHError(
            status_code=409,
            error_category="conflict_error",
            code="conflict_already_resolved",
            message="This ownership conflict has already been resolved with a different action or value.",
        )

    now = utcnow()
    canonical_updated = False

    if payload.resolution_action in ("accept_incoming", "custom_value"):
        model_cls = _ENTITY_TYPE_TO_MODEL.get(c.entity_type)
        if model_cls is None:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="unsupported_conflict_entity_type",
                message=f"Entity type '{c.entity_type}' does not support canonical conflict resolution.",
            )
        try:
            target_uuid = uuid.UUID(str(c.entity_id))
        except ValueError as exc:
            raise RCHError(
                status_code=422,
                error_category="validation_error",
                code="invalid_conflict_entity_id",
                message=f"Conflict entity_id '{c.entity_id}' is not a valid canonical UUID.",
            ) from exc

        target_obj = db.execute(
            select(model_cls)
            .where(
                model_cls.id == target_uuid,
                model_cls.organization_id == ctx.organization_id,
            )
            .with_for_update()
        ).scalar_one_or_none()
        if target_obj is None:
            raise NotFoundError(c.entity_type, c.entity_id)

        typed_val = _validate_and_coerce_field_value(model_cls, c.field_name, candidate_val)
        setattr(target_obj, c.field_name, typed_val)

        if hasattr(target_obj, "provenance"):
            prov = dict(getattr(target_obj, "provenance") or {})
            prov.update(
                {
                    "last_conflict_id": str(c.id),
                    "resolution_action": payload.resolution_action,
                    "resolved_by_user_id": str(ctx.user_id) if ctx.user_id else None,
                    "resolved_at": now.isoformat(),
                }
            )
            if payload.resolution_action == "accept_incoming" and c.incoming_source_connection_id:
                prov["source_connection_id"] = str(c.incoming_source_connection_id)
                prov["source_mode"] = "conflict_accept_incoming"
            elif payload.resolution_action == "custom_value":
                prov["source_mode"] = "manual_conflict_resolution"
            target_obj.provenance = prov

        if hasattr(target_obj, "as_of_timestamp"):
            target_obj.as_of_timestamp = now

        canonical_updated = True

    c.status = "resolved"
    c.resolution_action = payload.resolution_action
    c.resolved_value = candidate_val
    c.resolved_by_user_id = ctx.user_id
    c.resolved_at = now

    try:
        record_audit_event(
            db,
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            operation="ownership.conflict.resolved",
            result="success",
            message=f"Resolved conflict on {c.entity_type}.{c.field_name} via '{payload.resolution_action}'.",
            details={
                "conflict_id": str(c.id),
                "entity_type": c.entity_type,
                "entity_id": c.entity_id,
                "field_name": c.field_name,
                "resolution_action": payload.resolution_action,
                "canonical_updated": canonical_updated,
            },
        )
        db.flush()
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(c)
    return _conflict_to_resp(c)
