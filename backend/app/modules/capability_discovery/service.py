from __future__ import annotations

import uuid
from typing import Any
from urllib.parse import urljoin

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import utcnow
from app.core.errors import NotFoundError, RCHError
from app.core.security import TenantContext
from app.modules.audit.service import record_audit_event
from app.modules.auth_manager.service import resolve_auth_material
from app.modules.capability_discovery.models import DiscoveredCapability
from app.modules.capability_discovery.schemas import (
    DiscoveredCapabilityResponse,
    DiscoveryRunResult,
    ExplicitResourceCapabilityInput,
    RunDiscoveryRequest,
)
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.integration_engine.ssrf import validate_outbound_url

ALL_STANDARD_OPERATIONS = ("read", "list", "create", "update", "delete", "reserve", "compensate")


def _to_response(row: DiscoveredCapability) -> DiscoveredCapabilityResponse:
    return DiscoveredCapabilityResponse(
        id=row.id,
        organization_id=row.organization_id,
        connection_id=row.connection_id,
        resource_name=row.resource_name,
        discovery_source=row.discovery_source,
        metadata_available=row.metadata_available,
        endpoint_path=row.endpoint_path,
        fields=row.fields,
        relationships=row.relationships,
        supported_operations=row.supported_operations,
        unsupported_operations=row.unsupported_operations,
        supports_read=row.supports_read,
        supports_write=row.supports_write,
        supports_delete=row.supports_delete,
        discovered_at=row.discovered_at,
    )


def _get_connection(
    db: Session, organization_id: uuid.UUID, connection_id: uuid.UUID
) -> IntegrationConnection:
    conn = db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.id == connection_id,
            IntegrationConnection.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    if conn is None:
        raise NotFoundError("IntegrationConnection", connection_id)
    return conn


def _upsert_capability(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    manifest: ConnectorManifest,
    resource_name: str,
    discovery_source: str,
    metadata_available: bool,
    endpoint_path: str | None,
    fields: list[dict[str, Any]],
    relationships: list[dict[str, Any]],
    raw_operations: list[str],
) -> DiscoveredCapability:
    # Intersect with manifest restrictions so unsupported operations are shown accurately
    manifest_rw = manifest.read_write_capabilities.get(resource_name)
    allowed_ops = list(dict.fromkeys(op.lower() for op in raw_operations))
    if manifest_rw is not None:
        if not manifest_rw.get("write", False):
            allowed_ops = [op for op in allowed_ops if op not in ("create", "update", "reserve")]
        if not manifest_rw.get("delete", False):
            allowed_ops = [op for op in allowed_ops if op != "delete"]
        if not manifest_rw.get("compensate", False):
            allowed_ops = [op for op in allowed_ops if op != "compensate"]

    unsupported_ops = [op for op in ALL_STANDARD_OPERATIONS if op not in allowed_ops]
    supports_read = any(op in allowed_ops for op in ("read", "list"))
    supports_write = any(op in allowed_ops for op in ("create", "update", "reserve"))
    supports_delete = "delete" in allowed_ops

    existing = db.execute(
        select(DiscoveredCapability).where(
            DiscoveredCapability.connection_id == connection_id,
            DiscoveredCapability.resource_name == resource_name,
        )
    ).scalar_one_or_none()

    now = utcnow()
    if existing is None:
        existing = DiscoveredCapability(
            organization_id=organization_id,
            connection_id=connection_id,
            resource_name=resource_name,
            discovery_source=discovery_source,
            metadata_available=metadata_available,
            endpoint_path=endpoint_path,
            fields=fields,
            relationships=relationships,
            supported_operations=allowed_ops,
            unsupported_operations=unsupported_ops,
            supports_read=supports_read,
            supports_write=supports_write,
            supports_delete=supports_delete,
            discovered_at=now,
        )
        db.add(existing)
    else:
        existing.discovery_source = discovery_source
        existing.metadata_available = metadata_available
        existing.endpoint_path = endpoint_path
        existing.fields = fields
        existing.relationships = relationships
        existing.supported_operations = allowed_ops
        existing.unsupported_operations = unsupported_ops
        existing.supports_read = supports_read
        existing.supports_write = supports_write
        existing.supports_delete = supports_delete
        existing.discovered_at = now
    db.flush()
    return existing


def run_discovery(
    db: Session,
    ctx: TenantContext,
    connection_id: uuid.UUID,
    payload: RunDiscoveryRequest,
) -> DiscoveryRunResult:
    conn = _get_connection(db, ctx.organization_id, connection_id)
    manifest = db.get(ConnectorManifest, conn.connector_manifest_id)
    assert manifest is not None

    auth_headers, auth_query = resolve_auth_material(
        db,
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        actor_user_id=ctx.user_id,
        auto_refresh=True,
    )
    target_url = urljoin(conn.base_url.rstrip("/") + "/", payload.metadata_path.lstrip("/"))
    validated_url = validate_outbound_url(
        target_url,
        allow_test_provider_host=conn.is_test_provider,
        resolve_dns=True,
    )

    metadata_supported = False
    persisted: list[DiscoveredCapability] = []

    try:
        with httpx.Client(
            timeout=httpx.Timeout(float(conn.timeout_seconds)),
            follow_redirects=False,
        ) as client:
            resp = client.get(validated_url, headers=auth_headers, params=auth_query)
    except httpx.HTTPError as exc:
        raise RCHError(
            status_code=502,
            error_category="network_error",
            code="discovery_network_error",
            message=f"Network error during capability discovery: {exc}",
        ) from exc

    if resp.status_code in (401, 403):
        record_audit_event(
            db,
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            connection_id=conn.id,
            operation="capability_discovery.run",
            result="failure",
            error_category="authentication_error",
            message=f"Metadata discovery rejected with HTTP {resp.status_code}.",
        )
        db.commit()
        raise RCHError(
            status_code=502,
            error_category="authentication_error",
            code=f"discovery_http_{resp.status_code}",
            message=f"External provider rejected capability discovery credentials (HTTP {resp.status_code}).",
        )

    if resp.status_code == 200:
        try:
            body = resp.json()
        except Exception as exc:
            raise RCHError(
                status_code=502,
                error_category="malformed_response",
                code="discovery_invalid_json",
                message="Metadata discovery endpoint returned malformed JSON.",
            ) from exc

        resources = body.get("resources") if isinstance(body, dict) else None
        if isinstance(resources, list):
            metadata_supported = True
            for res in resources:
                if not isinstance(res, dict) or not res.get("name"):
                    continue
                cap = _upsert_capability(
                    db,
                    organization_id=ctx.organization_id,
                    connection_id=conn.id,
                    manifest=manifest,
                    resource_name=str(res["name"]),
                    discovery_source="api_metadata",
                    metadata_available=True,
                    endpoint_path=res.get("endpoint"),
                    fields=res.get("fields") or [],
                    relationships=res.get("relationships") or [],
                    raw_operations=res.get("operations") or ["read"],
                )
                persisted.append(cap)

    if not metadata_supported:
        # Provider does not expose live metadata discovery -> use explicit configured fallback if provided
        for exp in payload.explicit_fallback_resources:
            cap = _upsert_capability(
                db,
                organization_id=ctx.organization_id,
                connection_id=conn.id,
                manifest=manifest,
                resource_name=exp.resource_name,
                discovery_source="explicit_config",
                metadata_available=False,
                endpoint_path=exp.endpoint_path,
                fields=[f.model_dump(mode="json") for f in exp.fields],
                relationships=[r.model_dump(mode="json") for r in exp.relationships],
                raw_operations=exp.supported_operations,
            )
            persisted.append(cap)

    source = "api_metadata" if metadata_supported else "explicit_config"
    msg = (
        f"Discovered {len(persisted)} resources via live provider metadata."
        if metadata_supported
        else (
            f"Provider metadata endpoint ({payload.metadata_path}) returned HTTP {resp.status_code}; "
            f"recorded {len(persisted)} explicitly configured resource definitions."
        )
    )
    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        operation="capability_discovery.run",
        result="success",
        message=msg,
        details={
            "metadata_supported": metadata_supported,
            "discovery_source": source,
            "resources_count": len(persisted),
        },
    )
    db.commit()
    return DiscoveryRunResult(
        connection_id=conn.id,
        metadata_supported=metadata_supported,
        discovery_source=source,
        message=msg,
        capabilities=[_to_response(c) for c in persisted],
    )


def register_explicit_capabilities(
    db: Session,
    ctx: TenantContext,
    connection_id: uuid.UUID,
    resources: list[ExplicitResourceCapabilityInput],
) -> list[DiscoveredCapabilityResponse]:
    conn = _get_connection(db, ctx.organization_id, connection_id)
    manifest = db.get(ConnectorManifest, conn.connector_manifest_id)
    assert manifest is not None

    persisted: list[DiscoveredCapability] = []
    for exp in resources:
        cap = _upsert_capability(
            db,
            organization_id=ctx.organization_id,
            connection_id=conn.id,
            manifest=manifest,
            resource_name=exp.resource_name,
            discovery_source="explicit_config",
            metadata_available=False,
            endpoint_path=exp.endpoint_path,
            fields=[f.model_dump(mode="json") for f in exp.fields],
            relationships=[r.model_dump(mode="json") for r in exp.relationships],
            raw_operations=exp.supported_operations,
        )
        persisted.append(cap)

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        operation="capability_discovery.explicit_register",
        result="success",
        message=f"Registered {len(persisted)} explicitly configured resource capability definitions.",
        details={"resources": [p.resource_name for p in persisted]},
    )
    db.commit()
    return [_to_response(c) for c in persisted]


def list_capabilities(
    db: Session, ctx: TenantContext, connection_id: uuid.UUID
) -> list[DiscoveredCapabilityResponse]:
    _get_connection(db, ctx.organization_id, connection_id)
    rows = (
        db.execute(
            select(DiscoveredCapability)
            .where(
                DiscoveredCapability.organization_id == ctx.organization_id,
                DiscoveredCapability.connection_id == connection_id,
            )
            .order_by(DiscoveredCapability.resource_name.asc())
        )
        .scalars()
        .all()
    )
    return [_to_response(r) for r in rows]
