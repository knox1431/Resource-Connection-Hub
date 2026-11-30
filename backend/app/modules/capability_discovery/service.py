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
from app.modules.integration_engine.adapters import _safe_parse_xml, _strip_xml_ns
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


def _run_hubspot_discovery(
    db: Session,
    ctx: TenantContext,
    conn: IntegrationConnection,
    manifest: ConnectorManifest,
    auth_headers: dict[str, str],
    auth_query: dict[str, str],
) -> DiscoveryRunResult:
    object_specs = [
        ("contacts", "/crm/v3/objects/contacts", []),
        ("companies", "/crm/v3/objects/companies", []),
        (
            "deals",
            "/crm/v3/objects/deals",
            [
                {"field": "associations.companies", "target_resource": "companies"},
                {"field": "associations.contacts", "target_resource": "contacts"},
                {"field": "associations.line_items", "target_resource": "line_items"},
            ],
        ),
        ("products", "/crm/v3/objects/products", []),
        (
            "line_items",
            "/crm/v3/objects/line_items",
            [{"field": "associations.products", "target_resource": "products"}],
        ),
    ]
    persisted: list[DiscoveredCapability] = []
    missing_scope_resources: list[str] = []

    with httpx.Client(
        timeout=httpx.Timeout(float(conn.timeout_seconds)),
        follow_redirects=False,
    ) as client:
        for obj_name, obj_path, rels in object_specs:
            prop_url = urljoin(conn.base_url.rstrip("/") + "/", f"crm/v3/properties/{obj_name}")
            validated_url = validate_outbound_url(
                prop_url,
                allow_test_provider_host=conn.is_test_provider,
                resolve_dns=True,
            )
            try:
                resp = client.get(validated_url, headers=auth_headers, params=auth_query)
            except httpx.HTTPError as exc:
                raise RCHError(
                    status_code=502,
                    error_category="network_error",
                    code="discovery_network_error",
                    message=f"Network error during HubSpot property discovery: {exc}",
                ) from exc

            if resp.status_code == 401:
                record_audit_event(
                    db,
                    organization_id=ctx.organization_id,
                    actor_user_id=ctx.user_id,
                    connection_id=conn.id,
                    operation="capability_discovery.run",
                    result="failure",
                    error_category="authentication_error",
                    message="HubSpot property discovery rejected credentials (HTTP 401).",
                )
                db.commit()
                raise RCHError(
                    status_code=502,
                    error_category="authentication_error",
                    code="hubspot_discovery_unauthorized",
                    message="HubSpot rejected capability discovery credentials (HTTP 401).",
                )

            if resp.status_code == 403:
                missing_scope_resources.append(obj_name)
                cap = _upsert_capability(
                    db,
                    organization_id=ctx.organization_id,
                    connection_id=conn.id,
                    manifest=manifest,
                    resource_name=obj_name,
                    discovery_source="missing_scopes",
                    metadata_available=False,
                    endpoint_path=obj_path,
                    fields=[],
                    relationships=rels,
                    raw_operations=[],
                )
                persisted.append(cap)
                continue

            if resp.status_code == 200:
                body = resp.json()
                raw_props = body.get("results") if isinstance(body, dict) else []
                fields: list[dict[str, Any]] = []
                for p in (raw_props or [])[:50]:
                    if not isinstance(p, dict) or not p.get("name"):
                        continue
                    mod_meta = p.get("modificationMetadata") or {}
                    fields.append(
                        {
                            "name": str(p["name"]),
                            "type": str(p.get("type") or "string"),
                            "required": False,
                            "read_only": bool(mod_meta.get("readOnlyValue", False)),
                        }
                    )
                cap = _upsert_capability(
                    db,
                    organization_id=ctx.organization_id,
                    connection_id=conn.id,
                    manifest=manifest,
                    resource_name=obj_name,
                    discovery_source="api_metadata",
                    metadata_available=True,
                    endpoint_path=obj_path,
                    fields=fields,
                    relationships=rels,
                    raw_operations=["read", "list"],
                )
                persisted.append(cap)

    accessible_count = len(persisted) - len(missing_scope_resources)
    msg = f"Discovered {accessible_count} HubSpot CRM resources via live Properties API."
    if missing_scope_resources:
        msg += f" Additional HubSpot scopes required for: {', '.join(missing_scope_resources)}."

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        operation="capability_discovery.run",
        result="success",
        message=msg,
        details={
            "metadata_supported": accessible_count > 0,
            "discovery_source": "api_metadata",
            "resources_count": len(persisted),
            "missing_scope_resources": missing_scope_resources,
        },
    )
    db.commit()
    return DiscoveryRunResult(
        connection_id=conn.id,
        metadata_supported=accessible_count > 0,
        discovery_source="api_metadata",
        message=msg,
        capabilities=[_to_response(c) for c in persisted],
    )


def _run_erpnext_discovery(
    db: Session,
    ctx: TenantContext,
    conn: IntegrationConnection,
    manifest: ConnectorManifest,
    auth_headers: dict[str, str],
    auth_query: dict[str, str],
) -> DiscoveryRunResult:
    from app.modules.integration_engine.adapters import ErpNextVmsAdapter

    doctype_specs = [
        ("vendors", "Supplier", "/api/resource/Supplier", []),
        ("products", "Item", "/api/resource/Item", []),
        (
            "purchase_orders",
            "Purchase Order",
            "/api/resource/Purchase%20Order",
            [{"field": "supplier", "target_resource": "vendors"}],
        ),
        (
            "goods_receipts",
            "Purchase Receipt",
            "/api/resource/Purchase%20Receipt",
            [{"field": "supplier", "target_resource": "vendors"}],
        ),
    ]
    persisted: list[DiscoveredCapability] = []
    missing_perm_resources: list[str] = []

    with httpx.Client(
        timeout=httpx.Timeout(float(conn.timeout_seconds)),
        follow_redirects=False,
    ) as client:
        for res_name, doctype, obj_path, rels in doctype_specs:
            probe_url = validate_outbound_url(
                urljoin(conn.base_url.rstrip("/") + "/", obj_path.lstrip("/")),
                allow_test_provider_host=conn.is_test_provider,
                resolve_dns=True,
            )
            try:
                resp = client.get(
                    probe_url,
                    headers=auth_headers,
                    params={**auth_query, "limit_page_length": 1},
                )
            except httpx.HTTPError as exc:
                raise RCHError(
                    status_code=502,
                    error_category="network_error",
                    code="discovery_network_error",
                    message=f"Network error during ERPNext capability discovery: {exc}",
                ) from exc

            if resp.status_code == 401:
                record_audit_event(
                    db,
                    organization_id=ctx.organization_id,
                    actor_user_id=ctx.user_id,
                    connection_id=conn.id,
                    operation="capability_discovery.run",
                    result="failure",
                    error_category="authentication_error",
                    message="ERPNext rejected capability discovery credentials (HTTP 401).",
                )
                db.commit()
                raise RCHError(
                    status_code=502,
                    error_category="authentication_error",
                    code="erpnext_discovery_unauthorized",
                    message="ERPNext rejected capability discovery credentials (HTTP 401).",
                )

            if resp.status_code == 403:
                missing_perm_resources.append(res_name)
                cap = _upsert_capability(
                    db,
                    organization_id=ctx.organization_id,
                    connection_id=conn.id,
                    manifest=manifest,
                    resource_name=res_name,
                    discovery_source="missing_scopes",
                    metadata_available=False,
                    endpoint_path=obj_path,
                    fields=[],
                    relationships=rels,
                    raw_operations=[],
                )
                persisted.append(cap)
                continue

            if resp.status_code == 200:
                default_fields = ErpNextVmsAdapter.DEFAULT_DOCTYPE_FIELDS.get(doctype, [])
                fields: list[dict[str, Any]] = [
                    {
                        "name": fname,
                        "type": "string",
                        "required": fname == "name",
                        "read_only": fname in {"name", "modified", "docstatus"},
                    }
                    for fname in default_fields
                ]
                cap = _upsert_capability(
                    db,
                    organization_id=ctx.organization_id,
                    connection_id=conn.id,
                    manifest=manifest,
                    resource_name=res_name,
                    discovery_source="api_metadata",
                    metadata_available=True,
                    endpoint_path=obj_path,
                    fields=fields,
                    relationships=rels,
                    raw_operations=["read", "list"],
                )
                persisted.append(cap)

    accessible_count = len(persisted) - len(missing_perm_resources)
    msg = f"Discovered {accessible_count} ERPNext VMS DocTypes (read-only)."
    if missing_perm_resources:
        msg += f" Read permission required for: {', '.join(missing_perm_resources)}."

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        operation="capability_discovery.run",
        result="success",
        message=msg,
        details={
            "metadata_supported": accessible_count > 0,
            "discovery_source": "api_metadata",
            "resources_count": len(persisted),
            "missing_permission_resources": missing_perm_resources,
        },
    )
    db.commit()
    return DiscoveryRunResult(
        connection_id=conn.id,
        metadata_supported=accessible_count > 0,
        discovery_source="api_metadata",
        message=msg,
        capabilities=[_to_response(c) for c in persisted],
    )


def _run_odoo_discovery(
    db: Session,
    ctx: TenantContext,
    conn: IntegrationConnection,
    manifest: ConnectorManifest,
    auth_headers: dict[str, str],
    auth_query: dict[str, str],
) -> DiscoveryRunResult:
    from app.modules.integration_engine.adapters import OdooImsAdapter, get_provider_adapter

    adapter = get_provider_adapter("odoo-ims")
    assert isinstance(adapter, OdooImsAdapter)
    database = str((conn.extra_config or {}).get("database") or auth_headers.get("X-Odoo-Database") or "").strip()
    username = str(auth_headers.get("X-Odoo-Username") or "").strip()
    api_key = str(auth_headers.get("X-Odoo-Api-Key") or "").strip()
    if not database or not username or not api_key:
        raise RCHError(
            status_code=400,
            error_category="configuration_error",
            code="odoo_missing_config_or_credentials",
            message="Odoo capability discovery requires database name, username, and API key.",
        )

    endpoint_url = validate_outbound_url(
        conn.base_url.rstrip("/") + "/jsonrpc",
        allow_test_provider_host=conn.is_test_provider,
        resolve_dns=True,
    )

    model_specs = [
        ("products", "product.product", "/jsonrpc#product.product", ["read", "list"], []),
        (
            "inventory",
            "stock.quant",
            "/jsonrpc#stock.quant",
            ["read", "list"],
            [
                {"field": "product_id", "target_resource": "products"},
                {"field": "location_id", "target_resource": "locations"},
            ],
        ),
        ("locations", "stock.location", "/jsonrpc#stock.location", ["list"], []),
        ("vendors", "res.partner", "/jsonrpc#res.partner", ["read", "list"], []),
        (
            "purchase_orders",
            "purchase.order",
            "/jsonrpc#purchase.order",
            ["read", "list"],
            [{"field": "partner_id", "target_resource": "vendors"}],
        ),
        (
            "goods_receipts",
            "stock.picking",
            "/jsonrpc#stock.picking",
            ["read", "list"],
            [{"field": "partner_id", "target_resource": "vendors"}],
        ),
    ]
    persisted: list[DiscoveredCapability] = []
    missing_perm_resources: list[str] = []

    with httpx.Client(timeout=httpx.Timeout(float(conn.timeout_seconds)), follow_redirects=False) as client:
        uid = adapter._authenticate_jsonrpc(
            client=client,
            endpoint_url=endpoint_url,
            database=database,
            username=username,
            api_key=api_key,
            max_response_bytes=1_048_576,
        )
        for res_name, model_name, obj_path, ops, rels in model_specs:
            try:
                _, raw_fields = adapter._post_jsonrpc(
                    client=client,
                    endpoint_url=endpoint_url,
                    service="object",
                    method="execute_kw",
                    args=[
                        database,
                        uid,
                        api_key,
                        model_name,
                        "fields_get",
                        [],
                        {"attributes": ["string", "type", "required", "readonly"]},
                    ],
                    max_response_bytes=2_097_152,
                    adapter=adapter,
                )
            except RCHError as exc:
                if exc.error_category == "authorization_error":
                    missing_perm_resources.append(res_name)
                    cap = _upsert_capability(
                        db,
                        organization_id=ctx.organization_id,
                        connection_id=conn.id,
                        manifest=manifest,
                        resource_name=res_name,
                        discovery_source="missing_scopes",
                        metadata_available=False,
                        endpoint_path=obj_path,
                        fields=[],
                        relationships=rels,
                        raw_operations=[],
                    )
                    persisted.append(cap)
                    continue
                raise

            fields: list[dict[str, Any]] = []
            default_set = set(OdooImsAdapter.DEFAULT_MODEL_FIELDS.get(model_name, []))
            if isinstance(raw_fields, dict):
                # Prioritize standard model fields first, then up to 40 total fields
                ordered_keys = [k for k in OdooImsAdapter.DEFAULT_MODEL_FIELDS.get(model_name, []) if k in raw_fields]
                ordered_keys.extend(k for k in sorted(raw_fields.keys()) if k not in default_set)
                for fname in ordered_keys[:40]:
                    fmeta = raw_fields.get(fname) or {}
                    fields.append(
                        {
                            "name": str(fname),
                            "type": str(fmeta.get("type") or "string"),
                            "required": bool(fmeta.get("required", False)),
                            "read_only": bool(fmeta.get("readonly", False)),
                        }
                    )
            cap = _upsert_capability(
                db,
                organization_id=ctx.organization_id,
                connection_id=conn.id,
                manifest=manifest,
                resource_name=res_name,
                discovery_source="api_metadata",
                metadata_available=True,
                endpoint_path=obj_path,
                fields=fields,
                relationships=rels,
                raw_operations=ops,
            )
            persisted.append(cap)

    accessible_count = len(persisted) - len(missing_perm_resources)
    msg = f"Discovered {accessible_count} Odoo IMS models via JSON-RPC fields_get (read-only)."
    if missing_perm_resources:
        msg += f" Read permission required for: {', '.join(missing_perm_resources)}."

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        operation="capability_discovery.run",
        result="success",
        message=msg,
        details={
            "metadata_supported": accessible_count > 0,
            "discovery_source": "api_metadata",
            "resources_count": len(persisted),
            "missing_permission_resources": missing_perm_resources,
        },
    )
    db.commit()
    return DiscoveryRunResult(
        connection_id=conn.id,
        metadata_supported=accessible_count > 0,
        discovery_source="api_metadata",
        message=msg,
        capabilities=[_to_response(c) for c in persisted],
    )


def _unwrap_gql_type_name(type_obj: dict[str, Any] | None) -> tuple[str, bool]:
    """Unwrap GraphQL NON_NULL / LIST wrappers to (type_name, is_list)."""
    cur = type_obj
    is_list = False
    while isinstance(cur, dict):
        if cur.get("kind") == "LIST":
            is_list = True
        if cur.get("name"):
            return str(cur["name"]), is_list
        cur = cur.get("ofType")
    return "String", is_list


def _run_graphql_discovery(
    db: Session,
    ctx: TenantContext,
    conn: IntegrationConnection,
    manifest: ConnectorManifest,
    auth_headers: dict[str, str],
    auth_query: dict[str, str],
    payload: RunDiscoveryRequest,
) -> DiscoveryRunResult:
    graphql_path = str((conn.extra_config or {}).get("graphql_path") or "/graphql")
    target_url = urljoin(conn.base_url.rstrip("/") + "/", graphql_path.lstrip("/"))
    validated_url = validate_outbound_url(
        target_url,
        allow_test_provider_host=conn.is_test_provider,
        resolve_dns=True,
    )
    introspection_query = (
        "{ __schema { queryType { name fields { name type { name kind ofType { name kind ofType { name kind } } } } } "
        "types { name kind fields { name type { name kind ofType { name kind ofType { name kind } } } } } } }"
    )
    headers = dict(auth_headers)
    headers.setdefault("Content-Type", "application/json")
    try:
        with httpx.Client(timeout=httpx.Timeout(float(conn.timeout_seconds)), follow_redirects=False) as client:
            resp = client.post(
                validated_url,
                headers=headers,
                params=auth_query,
                json={"query": introspection_query},
            )
    except httpx.HTTPError as exc:
        raise RCHError(
            status_code=502,
            error_category="network_error",
            code="discovery_network_error",
            message=f"Network error during GraphQL introspection: {exc}",
        ) from exc

    if resp.status_code in (401, 403):
        raise RCHError(
            status_code=502,
            error_category="authentication_error",
            code=f"discovery_http_{resp.status_code}",
            message=f"External GraphQL provider rejected credentials (HTTP {resp.status_code}).",
        )

    persisted: list[DiscoveredCapability] = []
    metadata_supported = False
    if resp.status_code == 200:
        body = resp.json()
        schema = (body.get("data") or {}).get("__schema") if isinstance(body, dict) else None
        if isinstance(schema, dict):
            types_by_name = {
                str(t["name"]): t
                for t in (schema.get("types") or [])
                if isinstance(t, dict) and t.get("name")
            }
            query_fields = ((schema.get("queryType") or {}).get("fields") or [])
            if isinstance(query_fields, list) and query_fields:
                metadata_supported = True
                for qf in query_fields:
                    if not isinstance(qf, dict) or not qf.get("name"):
                        continue
                    res_name = str(qf["name"])
                    ret_type_name, _ = _unwrap_gql_type_name(qf.get("type"))
                    type_def = types_by_name.get(ret_type_name) or {}
                    discovered_fields: list[dict[str, Any]] = []
                    relationships: list[dict[str, Any]] = []
                    for tf in (type_def.get("fields") or []):
                        if not isinstance(tf, dict) or not tf.get("name"):
                            continue
                        f_type_name, f_is_list = _unwrap_gql_type_name(tf.get("type"))
                        f_type_def = types_by_name.get(f_type_name) or {}
                        if f_type_def.get("kind") == "OBJECT" and f_type_name not in ("PageInfo",):
                            relationships.append({"field": str(tf["name"]), "target": f_type_name, "many": f_is_list})
                        else:
                            discovered_fields.append({"name": str(tf["name"]), "type": f_type_name, "required": False})
                    persisted.append(
                        _upsert_capability(
                            db,
                            organization_id=ctx.organization_id,
                            connection_id=conn.id,
                            manifest=manifest,
                            resource_name=res_name,
                            discovery_source="api_metadata",
                            metadata_available=True,
                            endpoint_path=graphql_path,
                            fields=discovered_fields,
                            relationships=relationships,
                            raw_operations=["read", "list"],
                        )
                    )

    if not metadata_supported:
        for exp in payload.explicit_fallback_resources:
            persisted.append(
                _upsert_capability(
                    db,
                    organization_id=ctx.organization_id,
                    connection_id=conn.id,
                    manifest=manifest,
                    resource_name=exp.resource_name,
                    discovery_source="explicit_config",
                    metadata_available=False,
                    endpoint_path=exp.endpoint_path or graphql_path,
                    fields=[f.model_dump(mode="json") for f in exp.fields],
                    relationships=[r.model_dump(mode="json") for r in exp.relationships],
                    raw_operations=exp.supported_operations,
                )
            )

    source = "api_metadata" if metadata_supported else "explicit_config"
    msg = (
        f"Discovered {len(persisted)} GraphQL resources via __schema introspection."
        if metadata_supported
        else f"GraphQL introspection unavailable (HTTP {resp.status_code}); recorded {len(persisted)} explicit resources."
    )
    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        operation="capability_discovery.run",
        result="success",
        message=msg,
        details={"metadata_supported": metadata_supported, "discovery_source": source, "resources_count": len(persisted)},
    )
    db.commit()
    return DiscoveryRunResult(
        connection_id=conn.id,
        metadata_supported=metadata_supported,
        discovery_source=source,
        message=msg,
        capabilities=[_to_response(c) for c in persisted],
    )


def _run_soap_discovery(
    db: Session,
    ctx: TenantContext,
    conn: IntegrationConnection,
    manifest: ConnectorManifest,
    auth_headers: dict[str, str],
    auth_query: dict[str, str],
    payload: RunDiscoveryRequest,
) -> DiscoveryRunResult:
    wsdl_path = str((conn.extra_config or {}).get("wsdl_path") or "/soap?wsdl")
    soap_path = str((conn.extra_config or {}).get("soap_path") or "/soap")
    target_url = urljoin(conn.base_url.rstrip("/") + "/", wsdl_path.lstrip("/"))
    validated_url = validate_outbound_url(
        target_url,
        allow_test_provider_host=conn.is_test_provider,
        resolve_dns=True,
    )
    try:
        with httpx.Client(timeout=httpx.Timeout(float(conn.timeout_seconds)), follow_redirects=False) as client:
            resp = client.get(validated_url, headers=auth_headers, params=auth_query)
    except httpx.HTTPError as exc:
        raise RCHError(
            status_code=502,
            error_category="network_error",
            code="discovery_network_error",
            message=f"Network error during WSDL discovery: {exc}",
        ) from exc

    if resp.status_code in (401, 403):
        raise RCHError(
            status_code=502,
            error_category="authentication_error",
            code=f"discovery_http_{resp.status_code}",
            message=f"External SOAP provider rejected credentials (HTTP {resp.status_code}).",
        )

    persisted: list[DiscoveredCapability] = []
    metadata_supported = False
    if resp.status_code == 200 and resp.text.strip():
        root = _safe_parse_xml(resp.text)
        # Collect XSD complexType fields if present
        complex_fields: dict[str, list[dict[str, Any]]] = {}
        for ct in root.iter():
            if _strip_xml_ns(ct.tag) == "complexType" and ct.attrib.get("name"):
                ct_name = ct.attrib["name"]
                fields_list: list[dict[str, Any]] = []
                for el in ct.iter():
                    if _strip_xml_ns(el.tag) == "element" and el.attrib.get("name"):
                        fields_list.append(
                            {
                                "name": el.attrib["name"],
                                "type": el.attrib.get("type", "string").split(":")[-1],
                                "required": el.attrib.get("minOccurs", "1") != "0",
                            }
                        )
                complex_fields[ct_name] = fields_list

        op_names: list[str] = []
        for port_type in root.iter():
            if _strip_xml_ns(port_type.tag) == "portType":
                for op in port_type:
                    if _strip_xml_ns(op.tag) == "operation" and op.attrib.get("name"):
                        op_names.append(op.attrib["name"])

        if op_names:
            metadata_supported = True
            for op_name in dict.fromkeys(op_names):
                fields = complex_fields.get(f"{op_name}Response") or complex_fields.get(op_name) or []
                raw_ops = ["create"] if op_name.lower().startswith(("create", "add", "update")) else ["read", "list"]
                persisted.append(
                    _upsert_capability(
                        db,
                        organization_id=ctx.organization_id,
                        connection_id=conn.id,
                        manifest=manifest,
                        resource_name=op_name,
                        discovery_source="api_metadata",
                        metadata_available=True,
                        endpoint_path=soap_path,
                        fields=fields,
                        relationships=[],
                        raw_operations=raw_ops,
                    )
                )

    if not metadata_supported:
        for exp in payload.explicit_fallback_resources:
            persisted.append(
                _upsert_capability(
                    db,
                    organization_id=ctx.organization_id,
                    connection_id=conn.id,
                    manifest=manifest,
                    resource_name=exp.resource_name,
                    discovery_source="explicit_config",
                    metadata_available=False,
                    endpoint_path=exp.endpoint_path or soap_path,
                    fields=[f.model_dump(mode="json") for f in exp.fields],
                    relationships=[r.model_dump(mode="json") for r in exp.relationships],
                    raw_operations=exp.supported_operations,
                )
            )

    source = "api_metadata" if metadata_supported else "explicit_config"
    msg = (
        f"Discovered {len(persisted)} SOAP operations via WSDL."
        if metadata_supported
        else f"WSDL unavailable (HTTP {resp.status_code}); recorded {len(persisted)} explicit resources."
    )
    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        operation="capability_discovery.run",
        result="success",
        message=msg,
        details={"metadata_supported": metadata_supported, "discovery_source": source, "resources_count": len(persisted)},
    )
    db.commit()
    return DiscoveryRunResult(
        connection_id=conn.id,
        metadata_supported=metadata_supported,
        discovery_source=source,
        message=msg,
        capabilities=[_to_response(c) for c in persisted],
    )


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

    if manifest.connector_key == "hubspot-crm":
        return _run_hubspot_discovery(db, ctx, conn, manifest, auth_headers, auth_query)
    if manifest.connector_key == "erpnext-vms":
        return _run_erpnext_discovery(db, ctx, conn, manifest, auth_headers, auth_query)
    if manifest.connector_key == "odoo-ims":
        return _run_odoo_discovery(db, ctx, conn, manifest, auth_headers, auth_query)
    if manifest.connector_key == "generic-graphql":
        return _run_graphql_discovery(db, ctx, conn, manifest, auth_headers, auth_query, payload)
    if manifest.connector_key == "generic-soap":
        return _run_soap_discovery(db, ctx, conn, manifest, auth_headers, auth_query, payload)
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
