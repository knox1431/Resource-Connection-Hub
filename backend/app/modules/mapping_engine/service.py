from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import utcnow
from app.core.errors import NotFoundError, RCHError
from app.core.security import TenantContext
from app.modules.audit.service import record_audit_event
from app.modules.capability_discovery.models import DiscoveredCapability
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.mapping_engine.canonical_schemas import CANONICAL_ENTITY_SCHEMAS
from app.modules.mapping_engine.models import FieldMapping, FieldMappingHistory
from app.modules.mapping_engine.schemas import (
    CreateFieldMappingRequest,
    FieldMappingHistoryResponse,
    FieldMappingResponse,
    ReviewMappingRequest,
    SuggestMappingRequest,
    SuggestMappingResponse,
    TestMappingRequest,
    TestMappingResponse,
)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _to_response(m: FieldMapping) -> FieldMappingResponse:
    return FieldMappingResponse(
        id=m.id,
        organization_id=m.organization_id,
        connection_id=m.connection_id,
        external_resource=m.external_resource,
        canonical_entity_type=m.canonical_entity_type,
        version=m.version,
        status=m.status,
        origin=m.origin,
        is_high_impact=m.is_high_impact,
        requires_review=m.requires_review,
        reviewed_by_user_id=m.reviewed_by_user_id,
        reviewed_at=m.reviewed_at,
        rules=m.rules,
        validation_errors=m.validation_errors,
        is_valid=m.is_valid,
        created_at=m.created_at,
        updated_at=m.updated_at,
    )


def _apply_transform(value: Any, transform: str, args: dict[str, Any]) -> Any:
    if value is None:
        return None
    if transform == "none":
        return value
    if transform in ("trim", "lower", "upper", "to_string"):
        if isinstance(value, (dict, list)):
            raise ValueError(f"Cannot coerce {type(value).__name__} to string")
    if transform == "trim":
        return str(value).strip()
    if transform == "lower":
        return str(value).lower()
    if transform == "upper":
        return str(value).upper()
    if transform == "to_string":
        return str(value)
    if transform == "to_int":
        if isinstance(value, bool):
            raise ValueError("Cannot coerce boolean to integer")
        return int(float(value))
    if transform == "to_number":
        if isinstance(value, bool):
            raise ValueError("Cannot coerce boolean to number")
        num = float(value)
        if num != num or num in (float("inf"), float("-inf")):
            raise ValueError(f"Non-finite number '{value}' is not allowed")
        return num
    if transform == "to_bool":
        if isinstance(value, bool):
            return value
        s = str(value).strip().lower()
        if s in ("true", "1", "yes"):
            return True
        if s in ("false", "0", "no"):
            return False
        raise ValueError(f"Cannot coerce '{value}' to boolean")
    if transform == "prefix":
        return f"{args.get('value', '')}{value}"
    if transform == "suffix":
        return f"{value}{args.get('value', '')}"
    if transform == "map_enum":
        table = args.get("map") or {}
        return table.get(str(value), args.get("default", value))
    if transform == "false_to_null":
        if value is False or value == "":
            return None
        return value
    if transform == "array_index":
        if value is False or value is None:
            return None
        if isinstance(value, (list, tuple)):
            idx = int(args.get("index", 0))
            if -len(value) <= idx < len(value):
                return value[idx]
            return None
        return value
    if transform == "iso_datetime":
        if value is False or value is None or value == "":
            return None
        if isinstance(value, datetime):
            dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat()
        raw_s = str(value).strip()
        # Handle Odoo naive UTC 'YYYY-MM-DD HH:MM:SS' or ISO-8601 'Z'
        normalized = raw_s.replace("Z", "+00:00")
        if " " in normalized and "T" not in normalized:
            normalized = normalized.replace(" ", "T", 1)
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    raise ValueError(f"Unsupported transform '{transform}'")


_SEGMENT_RE = re.compile(r"^([^\[\]]+)(?:\[(\d+)\])?$")


def _extract_source_value(payload: dict[str, Any], source_field: str) -> tuple[Any, str | None]:
    """Extract a value from flat keys, dot-paths (e.g. 'properties.email'), or indexed arrays (e.g. 'product_id[0]')."""
    if source_field in payload:
        return payload[source_field], source_field

    parts = source_field.split(".")
    cur: Any = payload
    top_key: str | None = None
    for i, part in enumerate(parts):
        m = _SEGMENT_RE.match(part)
        if not m:
            return None, None
        key, idx_str = m.group(1), m.group(2)
        if i == 0:
            top_key = key
        if not isinstance(cur, dict) or key not in cur:
            return None, None
        cur = cur[key]
        if idx_str is not None:
            if cur is False or cur is None:
                return None, top_key
            if not isinstance(cur, (list, tuple)):
                return None, top_key
            idx = int(idx_str)
            if idx >= len(cur):
                return None, top_key
            cur = cur[idx]
    return cur, top_key


def _check_type(value: Any, expected_type: str) -> bool:
    if value is None:
        return True
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "email":
        return isinstance(value, str) and bool(_EMAIL_RE.match(value))
    if expected_type == "datetime":
        if isinstance(value, datetime):
            return True
        if not isinstance(value, str):
            return False
        try:
            datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return True
        except ValueError:
            return False
    return True


def _validate_rules_against_canonical(
    canonical_entity_type: str,
    rules: list[dict[str, Any]],
) -> list[str]:
    schema = CANONICAL_ENTITY_SCHEMAS.get(canonical_entity_type)
    if schema is None:
        return [
            f"Unknown canonical entity type '{canonical_entity_type}'. "
            f"Supported: {sorted(CANONICAL_ENTITY_SCHEMAS.keys())}."
        ]

    errors: list[str] = []
    canonical_fields = schema["fields"]
    mapped_targets: set[str] = set()

    for rule in rules:
        target = rule.get("target_field")
        if not target:
            errors.append("Rule is missing target_field.")
            continue
        if target in mapped_targets:
            errors.append(f"Duplicate mapping rule for target_field '{target}'.")
        mapped_targets.add(target)

        if target not in canonical_fields and not target.startswith("extensions."):
            errors.append(
                f"Target field '{target}' is not part of canonical '{canonical_entity_type}' schema "
                f"(use 'extensions.<name>' for provider-specific fields)."
            )
        if not rule.get("source_field") and rule.get("default_value") is None:
            errors.append(
                f"Rule for target '{target}' must provide either source_field or default_value."
            )

    for fname, meta in canonical_fields.items():
        if meta.get("required") and fname not in mapped_targets:
            errors.append(
                f"Required canonical field '{fname}' on '{canonical_entity_type}' is not mapped."
            )

    return errors


def execute_mapping_rules(
    canonical_entity_type: str,
    rules: list[dict[str, Any]],
    sample_payload: dict[str, Any],
) -> TestMappingResponse:
    schema = CANONICAL_ENTITY_SCHEMAS.get(canonical_entity_type)
    if schema is None:
        return TestMappingResponse(
            valid=False,
            canonical_output={},
            unknown_fields={},
            errors=[f"Unknown canonical entity type '{canonical_entity_type}'."],
        )

    canonical_fields = schema["fields"]
    output: dict[str, Any] = {}
    extensions: dict[str, Any] = {}
    errors: list[str] = []
    consumed_sources: set[str] = set()

    for rule in rules:
        source_field = rule.get("source_field")
        target_field = rule["target_field"]
        transform = rule.get("transform", "none")
        transform_args = rule.get("transform_args") or {}
        default_val = rule.get("default_value")

        raw_val = None
        if source_field:
            raw_val, top_key = _extract_source_value(sample_payload, source_field)
            if top_key:
                consumed_sources.add(top_key)
            else:
                consumed_sources.add(source_field)
        if raw_val is None and default_val is not None:
            raw_val = default_val

        try:
            transformed = _apply_transform(raw_val, transform, transform_args)
        except Exception as exc:
            errors.append(f"Transform error on '{target_field}': {exc}")
            continue

        if target_field.startswith("extensions."):
            extensions[target_field[len("extensions.") :]] = transformed
            continue

        field_meta = canonical_fields.get(target_field)
        if field_meta is None:
            errors.append(f"Unknown canonical target field '{target_field}'.")
            continue

        if field_meta.get("required") and (transformed is None or transformed == ""):
            # Product SKU and Vendor code are still required in mapping definitions,
            # but runtime null/empty values are routed to identity resolution
            # (e.g., tax_id match or IdentityAmbiguity awaiting_review).
            if not (canonical_entity_type in ("product", "vendor") and target_field in ("sku", "vendor_code")):
                errors.append(f"Required canonical field '{target_field}' evaluated to empty/null.")
                continue

        expected_type = rule.get("target_type") or field_meta["type"]
        if not _check_type(transformed, expected_type):
            errors.append(
                f"Type mismatch on '{target_field}': expected {expected_type}, got {type(transformed).__name__} ({transformed!r})."
            )
            continue

        output[target_field] = transformed

    if extensions:
        output["extensions"] = extensions

    unknown_fields = {k: v for k, v in sample_payload.items() if k not in consumed_sources}
    return TestMappingResponse(
        valid=len(errors) == 0,
        canonical_output=output,
        unknown_fields=unknown_fields,
        errors=errors,
    )


def suggest_mappings(
    db: Session, ctx: TenantContext, payload: SuggestMappingRequest
) -> SuggestMappingResponse:
    conn = db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.id == payload.connection_id,
            IntegrationConnection.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if conn is None:
        raise NotFoundError("IntegrationConnection", payload.connection_id)

    schema = CANONICAL_ENTITY_SCHEMAS.get(payload.canonical_entity_type)
    if schema is None:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="unknown_canonical_entity",
            message=f"Unknown canonical entity type '{payload.canonical_entity_type}'.",
        )

    source_fields = list(payload.sample_fields)
    if not source_fields:
        cap = db.execute(
            select(DiscoveredCapability).where(
                DiscoveredCapability.organization_id == ctx.organization_id,
                DiscoveredCapability.connection_id == conn.id,
                DiscoveredCapability.resource_name == payload.external_resource,
            )
        ).scalar_one_or_none()
        if cap:
            source_fields = [str(f["name"]) for f in cap.fields if isinstance(f, dict) and f.get("name")]

    lower_map = {sf.lower(): sf for sf in source_fields}
    suggested_rules: list[dict[str, Any]] = []
    unmatched_required: list[str] = []

    for target_name, meta in schema["fields"].items():
        candidates = [target_name.lower(), *[a.lower() for a in meta.get("aliases", [])]]
        matched = None
        for cand in candidates:
            if cand in lower_map:
                matched = lower_map[cand]
                break
        if matched:
            suggested_rules.append(
                {
                    "source_field": matched,
                    "target_field": target_name,
                    "target_type": meta["type"],
                    "transform": "to_number" if meta["type"] == "number" else "trim",
                    "transform_args": {},
                    "default_value": None,
                    "required": bool(meta.get("required", False)),
                }
            )
        elif meta.get("required"):
            unmatched_required.append(target_name)

    is_high_impact = bool(schema["high_impact"])
    return SuggestMappingResponse(
        canonical_entity_type=payload.canonical_entity_type,
        is_high_impact=is_high_impact,
        requires_review_before_activation=True,
        suggested_rules=suggested_rules,
        unmatched_canonical_required_fields=unmatched_required,
    )


def create_mapping(
    db: Session, ctx: TenantContext, payload: CreateFieldMappingRequest
) -> FieldMappingResponse:
    conn = db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.id == payload.connection_id,
            IntegrationConnection.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if conn is None:
        raise NotFoundError("IntegrationConnection", payload.connection_id)

    rules_dump = [r.model_dump(mode="json") for r in payload.rules]
    errors = _validate_rules_against_canonical(payload.canonical_entity_type, rules_dump)
    schema = CANONICAL_ENTITY_SCHEMAS.get(payload.canonical_entity_type, {})
    is_high_impact = bool(schema.get("high_impact", False))
    requires_review = is_high_impact or payload.origin == "assisted_suggestion"

    max_v = db.execute(
        select(func.max(FieldMapping.version)).where(
            FieldMapping.connection_id == conn.id,
            FieldMapping.external_resource == payload.external_resource,
            FieldMapping.canonical_entity_type == payload.canonical_entity_type,
        )
    ).scalar_one()

    mapping = FieldMapping(
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        external_resource=payload.external_resource,
        canonical_entity_type=payload.canonical_entity_type,
        version=(max_v or 0) + 1,
        status="draft",
        origin=payload.origin,
        is_high_impact=is_high_impact,
        requires_review=requires_review,
        rules=rules_dump,
        validation_errors=errors,
        is_valid=len(errors) == 0,
    )
    db.add(mapping)
    db.flush()

    db.add(
        FieldMappingHistory(
            organization_id=ctx.organization_id,
            field_mapping_id=mapping.id,
            actor_user_id=ctx.user_id,
            action="created",
            notes=f"Created v{mapping.version} ({mapping.origin}).",
            snapshot_rules=rules_dump,
        )
    )
    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        operation="mapping_engine.create",
        result="success" if mapping.is_valid else "failure",
        error_category=None if mapping.is_valid else "validation_error",
        message=f"Created field mapping v{mapping.version} ({payload.external_resource} -> {payload.canonical_entity_type}).",
        details={
            "mapping_id": str(mapping.id),
            "is_high_impact": is_high_impact,
            "requires_review": requires_review,
            "validation_errors": errors,
        },
    )
    db.commit()
    db.refresh(mapping)
    return _to_response(mapping)


def _get_mapping(db: Session, org_id: uuid.UUID, mapping_id: uuid.UUID) -> FieldMapping:
    m = db.execute(
        select(FieldMapping).where(
            FieldMapping.id == mapping_id,
            FieldMapping.organization_id == org_id,
        )
    ).scalar_one_or_none()
    if m is None:
        raise NotFoundError("FieldMapping", mapping_id)
    return m


def review_mapping(
    db: Session, ctx: TenantContext, mapping_id: uuid.UUID, payload: ReviewMappingRequest
) -> FieldMappingResponse:
    m = _get_mapping(db, ctx.organization_id, mapping_id)
    if not m.is_valid:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="cannot_review_invalid_mapping",
            message="Mapping has validation errors and cannot be approved.",
            details={"validation_errors": m.validation_errors},
        )
    m.reviewed_by_user_id = ctx.user_id
    m.reviewed_at = utcnow()
    db.add(
        FieldMappingHistory(
            organization_id=ctx.organization_id,
            field_mapping_id=m.id,
            actor_user_id=ctx.user_id,
            action="reviewed",
            notes=payload.notes or "Approved after human review.",
            snapshot_rules=m.rules,
        )
    )
    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=m.connection_id,
        operation="mapping_engine.review",
        result="success",
        message=f"Approved field mapping v{m.version}.",
        details={"mapping_id": str(m.id)},
    )
    db.commit()
    db.refresh(m)
    return _to_response(m)


def _rules_fingerprint(mapping: FieldMapping) -> str:
    encoded = json.dumps(
        [str(mapping.id), mapping.version, mapping.canonical_entity_type, mapping.rules],
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def activate_mapping(db: Session, ctx: TenantContext, mapping_id: uuid.UUID) -> FieldMappingResponse:
    m = _get_mapping(db, ctx.organization_id, mapping_id)
    if not m.is_valid:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="mapping_validation_failed",
            message="Cannot activate invalid mapping.",
            details={"validation_errors": m.validation_errors},
        )
    if m.requires_review and m.reviewed_by_user_id is None:
        raise RCHError(
            status_code=400,
            error_category="approval_required",
            code="mapping_review_required",
            message="High-impact or assisted field mappings require explicit review before activation.",
            remediation="Submit review approval via POST /api/v1/mappings/{id}/review first.",
        )

    db.execute(
        select(IntegrationConnection.id)
        .where(IntegrationConnection.id == m.connection_id)
        .with_for_update()
    )
    db.refresh(m, with_for_update=True)
    if m.status == "active":
        return _to_response(m)
    if m.validated_rules_hash != _rules_fingerprint(m):
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="mapping_dry_run_required",
            message="Run a passing dry-run for this mapping version before activation.",
        )

    others = (
        db.execute(
            select(FieldMapping).where(
                FieldMapping.connection_id == m.connection_id,
                FieldMapping.external_resource == m.external_resource,
                FieldMapping.canonical_entity_type == m.canonical_entity_type,
                FieldMapping.status == "active",
            )
        )
        .scalars()
        .all()
    )
    for o in others:
        o.status = "inactive"

    m.status = "active"
    db.add(
        FieldMappingHistory(
            organization_id=ctx.organization_id,
            field_mapping_id=m.id,
            actor_user_id=ctx.user_id,
            action="activated",
            notes=f"Activated mapping v{m.version}.",
            snapshot_rules=m.rules,
        )
    )
    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=m.connection_id,
        operation="mapping_engine.activate",
        result="success",
        message=f"Activated mapping v{m.version} ({m.external_resource} -> {m.canonical_entity_type}).",
        details={"mapping_id": str(m.id)},
    )
    db.commit()
    db.refresh(m)
    return _to_response(m)


def deactivate_mapping(db: Session, ctx: TenantContext, mapping_id: uuid.UUID) -> FieldMappingResponse:
    m = _get_mapping(db, ctx.organization_id, mapping_id)
    m.status = "inactive"
    db.add(
        FieldMappingHistory(
            organization_id=ctx.organization_id,
            field_mapping_id=m.id,
            actor_user_id=ctx.user_id,
            action="deactivated",
            notes="Deactivated mapping.",
            snapshot_rules=m.rules,
        )
    )
    db.commit()
    db.refresh(m)
    return _to_response(m)


def test_mapping(
    db: Session, ctx: TenantContext, mapping_id: uuid.UUID, payload: TestMappingRequest
) -> TestMappingResponse:
    m = _get_mapping(db, ctx.organization_id, mapping_id)
    db.refresh(m, with_for_update=True)
    result = execute_mapping_rules(m.canonical_entity_type, m.rules, payload.sample_payload)
    m.validated_rules_hash = _rules_fingerprint(m) if result.valid else None
    db.commit()
    return result


def list_mappings(
    db: Session, ctx: TenantContext, connection_id: uuid.UUID | None = None
) -> list[FieldMappingResponse]:
    filters = [FieldMapping.organization_id == ctx.organization_id]
    if connection_id:
        filters.append(FieldMapping.connection_id == connection_id)
    rows = (
        db.execute(
            select(FieldMapping)
            .where(*filters)
            .order_by(FieldMapping.created_at.desc())
        )
        .scalars()
        .all()
    )
    return [_to_response(r) for r in rows]


def list_mapping_history(
    db: Session, ctx: TenantContext, mapping_id: uuid.UUID
) -> list[FieldMappingHistoryResponse]:
    _get_mapping(db, ctx.organization_id, mapping_id)
    rows = (
        db.execute(
            select(FieldMappingHistory)
            .where(
                FieldMappingHistory.organization_id == ctx.organization_id,
                FieldMappingHistory.field_mapping_id == mapping_id,
            )
            .order_by(FieldMappingHistory.created_at.desc())
        )
        .scalars()
        .all()
    )
    return [
        FieldMappingHistoryResponse(
            id=r.id,
            field_mapping_id=r.field_mapping_id,
            actor_user_id=r.actor_user_id,
            action=r.action,
            notes=r.notes,
            created_at=r.created_at,
        )
        for r in rows
    ]
