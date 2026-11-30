from __future__ import annotations

import hashlib
import json
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError, RCHError
from app.core.security import TenantContext
from app.modules.audit.service import record_audit_event
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.connector_registry.schemas import (
    ConnectorManifestResponse,
    ManifestStatus,
    RegisterConnectorManifestRequest,
)


def _to_response(model: ConnectorManifest) -> ConnectorManifestResponse:
    return ConnectorManifestResponse(
        id=model.id,
        organization_id=model.organization_id,
        connector_key=model.connector_key,
        provider_name=model.provider_name,
        product_name=model.product_name,
        product_version=model.product_version,
        connector_version=model.connector_version,
        status=ManifestStatus(model.status),
        is_test_provider=model.is_test_provider,
        description=model.description,
        auth_methods=model.auth_methods,
        supported_resources=model.supported_resources,
        supported_operations=model.supported_operations,
        read_write_capabilities=model.read_write_capabilities,
        pagination_capabilities=model.pagination_capabilities,
        webhook_capabilities=model.webhook_capabilities,
        polling_capabilities=model.polling_capabilities,
        rate_limit_behavior=model.rate_limit_behavior,
        known_restrictions=model.known_restrictions,
        manifest_checksum=model.manifest_checksum,
        created_at=model.created_at,
        updated_at=model.updated_at,
    )


def register_manifest(
    db: Session,
    ctx: TenantContext,
    payload: RegisterConnectorManifestRequest,
) -> ConnectorManifestResponse:
    env_norm = (get_settings().rch_env or "").strip().lower()
    if payload.is_test_provider:
        if payload.connector_key != "generic-local-test-provider" and not (
            env_norm in ("development", "test", "local")
            and payload.connector_key == "odoo-ims"
        ):
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="invalid_test_provider_manifest",
                message=f"Connector '{payload.connector_key}' cannot be registered with is_test_provider=true.",
            )

    existing = db.execute(
        select(ConnectorManifest).where(
            ConnectorManifest.organization_id == ctx.organization_id,
            ConnectorManifest.connector_key == payload.connector_key,
            ConnectorManifest.connector_version == payload.connector_version,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(
            f"Connector '{payload.connector_key}' version '{payload.connector_version}' is already registered.",
            code="connector_manifest_version_exists",
            remediation="Increment connector_version to publish a new immutable capability manifest.",
        )

    resources_dump = [r.model_dump(mode="json") for r in payload.supported_resources]
    rw_matrix = {
        r.name: {
            "read": r.supports_read,
            "write": r.supports_write,
            "delete": r.supports_delete,
            "compensate": r.supports_compensation,
        }
        for r in payload.supported_resources
    }
    canonical_payload = payload.model_dump(mode="json")
    checksum = hashlib.sha256(
        json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    manifest = ConnectorManifest(
        organization_id=ctx.organization_id,
        connector_key=payload.connector_key,
        provider_name=payload.provider_name,
        product_name=payload.product_name,
        product_version=payload.product_version,
        connector_version=payload.connector_version,
        status=ManifestStatus.ACTIVE.value,
        is_test_provider=payload.is_test_provider,
        description=payload.description,
        auth_methods=[m.value for m in payload.auth_methods],
        supported_resources=resources_dump,
        supported_operations=[op.value for op in payload.supported_operations],
        read_write_capabilities=rw_matrix,
        pagination_capabilities=payload.pagination_capabilities.model_dump(mode="json"),
        webhook_capabilities=payload.webhook_capabilities.model_dump(mode="json"),
        polling_capabilities=payload.polling_capabilities.model_dump(mode="json"),
        rate_limit_behavior=payload.rate_limit_behavior.model_dump(mode="json"),
        known_restrictions=payload.known_restrictions,
        manifest_checksum=checksum,
    )
    db.add(manifest)
    db.flush()

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connector_id=f"{manifest.connector_key}@{manifest.connector_version}",
        operation="connector_registry.register",
        result="success",
        message=f"Registered connector manifest {manifest.connector_key}@{manifest.connector_version}.",
        details={
            "manifest_id": str(manifest.id),
            "provider_name": manifest.provider_name,
            "is_test_provider": manifest.is_test_provider,
            "checksum": checksum,
        },
    )
    db.commit()
    db.refresh(manifest)
    return _to_response(manifest)


def list_manifests(
    db: Session,
    ctx: TenantContext,
    *,
    connector_key: str | None = None,
    status_filter: ManifestStatus | None = None,
) -> list[ConnectorManifestResponse]:
    filters = [ConnectorManifest.organization_id == ctx.organization_id]
    if connector_key:
        filters.append(ConnectorManifest.connector_key == connector_key)
    if status_filter:
        filters.append(ConnectorManifest.status == status_filter.value)

    rows = (
        db.execute(
            select(ConnectorManifest)
            .where(*filters)
            .order_by(ConnectorManifest.connector_key.asc(), ConnectorManifest.created_at.desc())
        )
        .scalars()
        .all()
    )
    return [_to_response(r) for r in rows]


def get_manifest(
    db: Session,
    ctx: TenantContext,
    manifest_id: uuid.UUID,
) -> ConnectorManifestResponse:
    manifest = db.execute(
        select(ConnectorManifest).where(
            ConnectorManifest.id == manifest_id,
            ConnectorManifest.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if manifest is None:
        raise NotFoundError("ConnectorManifest", manifest_id)
    return _to_response(manifest)


def update_manifest_status(
    db: Session,
    ctx: TenantContext,
    manifest_id: uuid.UUID,
    new_status: ManifestStatus,
) -> ConnectorManifestResponse:
    manifest = db.execute(
        select(ConnectorManifest).where(
            ConnectorManifest.id == manifest_id,
            ConnectorManifest.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if manifest is None:
        raise NotFoundError("ConnectorManifest", manifest_id)

    old_status = manifest.status
    manifest.status = new_status.value
    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connector_id=f"{manifest.connector_key}@{manifest.connector_version}",
        operation="connector_registry.status_update",
        result="success",
        message=f"Updated connector manifest status from {old_status} to {new_status.value}.",
        details={"manifest_id": str(manifest.id), "old_status": old_status, "new_status": new_status.value},
    )
    db.commit()
    db.refresh(manifest)
    return _to_response(manifest)
