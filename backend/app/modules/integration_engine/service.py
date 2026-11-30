from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError, RCHError
from app.core.redaction import redact_data
from app.core.security import TenantContext
from app.modules.audit.service import record_audit_event
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.integration_engine.adapters import (
    GENERIC_SYSTEM_CATEGORIES,
    ProviderAdapter,
    SystemCategory,
    evaluate_provider_readiness,
    get_provider_adapter,
    list_provider_adapters,
    resolve_adapter_for_connector_key,
)
from app.modules.integration_engine.http_client import execute_outbound_operation
from app.modules.integration_engine.models import IntegrationConnection, IntegrationDefinition
from app.modules.integration_engine.openapi_importer import parse_and_validate_openapi
from app.modules.integration_engine.schemas import (
    ConnectionResponse,
    ConnectionStatus,
    CreateConnectionRequest,
    CreateIntegrationDefinitionRequest,
    ExecuteRequestInput,
    ExecuteRequestResponse,
    ImportOpenAPIRequest,
    IntegrationDefinitionResponse,
    ProviderAdapterSummaryResponse,
    ValidateAdapterConfigRequest,
    ValidateAdapterConfigResponse,
)
from app.modules.integration_engine.ssrf import validate_outbound_url


def _conn_to_response(conn: IntegrationConnection) -> ConnectionResponse:
    return ConnectionResponse(
        id=conn.id,
        organization_id=conn.organization_id,
        connector_manifest_id=conn.connector_manifest_id,
        name=conn.name,
        status=ConnectionStatus(conn.status),
        auth_method=conn.auth_method,
        base_url=conn.base_url,
        is_test_provider=conn.is_test_provider,
        timeout_seconds=conn.timeout_seconds,
        max_response_bytes=conn.max_response_bytes,
        rate_limit_rpm=conn.rate_limit_rpm,
        max_retries=conn.max_retries,
        health_status=conn.health_status,
        last_health_check_at=conn.last_health_check_at,
        last_error_message=conn.last_error_message,
        extra_config=redact_data(conn.extra_config),
        created_at=conn.created_at,
        updated_at=conn.updated_at,
    )


def _def_to_response(defn: IntegrationDefinition) -> IntegrationDefinitionResponse:
    return IntegrationDefinitionResponse(
        id=defn.id,
        organization_id=defn.organization_id,
        connection_id=defn.connection_id,
        version=defn.version,
        status=defn.status,
        base_url=defn.base_url,
        default_headers=redact_data(defn.default_headers),
        default_query_params=defn.default_query_params,
        auth_reference=redact_data(defn.auth_reference),
        resources=defn.resources,
        pagination_rules=defn.pagination_rules,
        rate_limit_settings=defn.rate_limit_settings,
        timeout_settings=defn.timeout_settings,
        error_mappings=defn.error_mappings,
        openapi_source_checksum=defn.openapi_source_checksum,
        is_validated=defn.is_validated,
        validation_errors=defn.validation_errors,
        created_at=defn.created_at,
        updated_at=defn.updated_at,
    )


def _get_connection_or_404(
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


def create_connection(
    db: Session, ctx: TenantContext, payload: CreateConnectionRequest
) -> ConnectionResponse:
    manifest = db.execute(
        select(ConnectorManifest).where(
            ConnectorManifest.id == payload.connector_manifest_id,
            ConnectorManifest.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if manifest is None:
        raise NotFoundError("ConnectorManifest", payload.connector_manifest_id)
    if manifest.status != "active":
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="manifest_not_active",
            message=f"Connector manifest '{manifest.connector_key}@{manifest.connector_version}' is not active.",
        )
    explicit_adapter = get_provider_adapter(manifest.connector_key)
    allowed_methods = set(manifest.auth_methods)
    if manifest.connector_key == "generic-rest" and explicit_adapter is not None:
        allowed_methods.update(explicit_adapter.provider_metadata().supported_auth_methods)

    if payload.auth_method.value not in allowed_methods:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="auth_method_not_supported_by_manifest",
            message=(
                f"Auth method '{payload.auth_method.value}' is not declared in connector manifest "
                f"'{manifest.connector_key}@{manifest.connector_version}'."
            ),
            remediation=f"Choose one of: {', '.join(sorted(allowed_methods))}.",
        )

    health_method = (payload.extra_config or {}).get("health_check_method")
    if health_method is not None:
        if str(health_method).upper() not in {"GET", "HEAD", "POST"}:
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="invalid_health_check_method",
                message=f"Unsupported health_check_method '{health_method}'. Use GET, HEAD, or POST.",
            )
    health_path = (payload.extra_config or {}).get("health_check_path")
    if health_path is not None and str(health_path).strip() and not str(health_path).strip().startswith("/"):
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="invalid_health_check_path",
            message="health_check_path must start with '/' (for example '/posts/1' or '/health').",
        )

    existing = db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.organization_id == ctx.organization_id,
            IntegrationConnection.name == payload.name,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(
            f"Connection named '{payload.name}' already exists in this organization.",
            code="connection_name_exists",
        )

    # Validate base_url against SSRF rules immediately at configuration time
    validated_url = validate_outbound_url(
        payload.base_url,
        allow_test_provider_host=manifest.is_test_provider,
        resolve_dns=True,
    )

    # Validate against formal provider adapter contract when connector_key matches a registered adapter
    if explicit_adapter is not None:
        cfg_check = explicit_adapter.validate_configuration(
            base_url=validated_url,
            auth_method=payload.auth_method.value,
            extra_config=payload.extra_config,
            resolve_dns=False,
        )
        if not cfg_check.valid:
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="adapter_configuration_invalid",
                message="; ".join(cfg_check.errors),
                details={
                    "adapter_key": explicit_adapter.adapter_key(),
                    "errors": cfg_check.errors,
                },
            )

    conn = IntegrationConnection(
        organization_id=ctx.organization_id,
        connector_manifest_id=manifest.id,
        name=payload.name,
        status=ConnectionStatus.DRAFT.value,
        auth_method=payload.auth_method.value,
        base_url=validated_url,
        is_test_provider=manifest.is_test_provider,
        timeout_seconds=payload.timeout_seconds,
        max_response_bytes=payload.max_response_bytes,
        rate_limit_rpm=payload.rate_limit_rpm,
        max_retries=payload.max_retries,
        extra_config=payload.extra_config,
    )
    db.add(conn)
    db.flush()

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        connector_id=f"{manifest.connector_key}@{manifest.connector_version}",
        operation="integration_connection.create",
        result="success",
        message=f"Created integration connection '{conn.name}'.",
        details={
            "auth_method": conn.auth_method,
            "base_url": conn.base_url,
            "is_test_provider": conn.is_test_provider,
        },
    )
    db.commit()
    db.refresh(conn)
    return _conn_to_response(conn)


def list_connections(db: Session, ctx: TenantContext) -> list[ConnectionResponse]:
    rows = (
        db.execute(
            select(IntegrationConnection)
            .where(IntegrationConnection.organization_id == ctx.organization_id)
            .order_by(IntegrationConnection.created_at.desc())
        )
        .scalars()
        .all()
    )
    return [_conn_to_response(r) for r in rows]


def get_connection(
    db: Session, ctx: TenantContext, connection_id: uuid.UUID
) -> ConnectionResponse:
    return _conn_to_response(_get_connection_or_404(db, ctx.organization_id, connection_id))


def _next_definition_version(db: Session, connection_id: uuid.UUID) -> int:
    current_max = db.execute(
        select(func.max(IntegrationDefinition.version)).where(
            IntegrationDefinition.connection_id == connection_id
        )
    ).scalar_one()
    return (current_max or 0) + 1


def _validate_definition(
    conn: IntegrationConnection,
    manifest: ConnectorManifest,
    base_url: str,
    resources: list[dict[str, Any]],
    pagination_rules: dict[str, Any],
) -> list[str]:
    errors: list[str] = []
    try:
        validate_outbound_url(
            base_url,
            allow_test_provider_host=conn.is_test_provider,
            resolve_dns=True,
        )
    except RCHError as exc:
        errors.append(exc.message)

    seen_names: set[str] = set()
    for res in resources:
        name = str(res.get("name", ""))
        if name in seen_names:
            errors.append(f"Duplicate resource definition name '{name}'.")
        seen_names.add(name)
        path = str(res.get("path", ""))
        if not path.startswith("/"):
            errors.append(f"Resource '{name}' path '{path}' must start with '/'.")

    strategy = pagination_rules.get("strategy", "none")
    allowed_strategies = set(manifest.pagination_capabilities.get("strategies", []))
    if strategy != "none" and allowed_strategies and strategy not in allowed_strategies:
        errors.append(
            f"Pagination strategy '{strategy}' is not supported by connector manifest "
            f"(supported: {sorted(allowed_strategies)})."
        )
    return errors


def create_definition(
    db: Session,
    ctx: TenantContext,
    connection_id: uuid.UUID,
    payload: CreateIntegrationDefinitionRequest,
) -> IntegrationDefinitionResponse:
    conn = _get_connection_or_404(db, ctx.organization_id, connection_id)
    manifest = db.get(ConnectorManifest, conn.connector_manifest_id)
    assert manifest is not None

    resources_dump = [r.model_dump(mode="json") for r in payload.resources]
    pagination_dump = payload.pagination_rules.model_dump(mode="json")
    errors = _validate_definition(conn, manifest, payload.base_url, resources_dump, pagination_dump)
    is_valid = len(errors) == 0

    defn = IntegrationDefinition(
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        version=_next_definition_version(db, conn.id),
        status="validated" if is_valid else "draft",
        base_url=payload.base_url,
        default_headers=payload.default_headers,
        default_query_params=payload.default_query_params,
        auth_reference=payload.auth_reference,
        resources=resources_dump,
        pagination_rules=pagination_dump,
        rate_limit_settings=payload.rate_limit_settings.model_dump(mode="json"),
        timeout_settings=payload.timeout_settings.model_dump(mode="json"),
        error_mappings=payload.error_mappings,
        is_validated=is_valid,
        validation_errors=errors,
    )
    db.add(defn)
    db.flush()

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        connector_id=f"{manifest.connector_key}@{manifest.connector_version}",
        operation="integration_definition.create",
        result="success" if is_valid else "failure",
        error_category=None if is_valid else "validation_error",
        message=f"Created integration definition v{defn.version} (validated={is_valid}).",
        details={"definition_id": str(defn.id), "validation_errors": errors},
    )
    db.commit()
    db.refresh(defn)
    return _def_to_response(defn)


def import_openapi_definition(
    db: Session,
    ctx: TenantContext,
    connection_id: uuid.UUID,
    payload: ImportOpenAPIRequest,
) -> IntegrationDefinitionResponse:
    conn = _get_connection_or_404(db, ctx.organization_id, connection_id)
    manifest = db.get(ConnectorManifest, conn.connector_manifest_id)
    assert manifest is not None

    parsed = parse_and_validate_openapi(payload.spec_content)
    base_url = (payload.base_url_override or parsed["base_url"] or conn.base_url).strip()
    pagination_dump = payload.pagination_rules.model_dump(mode="json")
    errors = _validate_definition(conn, manifest, base_url, parsed["resources"], pagination_dump)
    is_valid = len(errors) == 0

    defn = IntegrationDefinition(
        organization_id=ctx.organization_id,
        connection_id=conn.id,
        version=_next_definition_version(db, conn.id),
        status="validated" if is_valid else "draft",
        base_url=base_url,
        default_headers={},
        default_query_params={},
        auth_reference={},
        resources=parsed["resources"],
        pagination_rules=pagination_dump,
        rate_limit_settings=payload.rate_limit_settings.model_dump(mode="json"),
        timeout_settings=payload.timeout_settings.model_dump(mode="json"),
        error_mappings={},
        openapi_source_checksum=parsed["checksum"],
        is_validated=is_valid,
        validation_errors=errors,
    )
    db.add(defn)
    db.flush()

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        connector_id=f"{manifest.connector_key}@{manifest.connector_version}",
        operation="integration_definition.import_openapi",
        result="success" if is_valid else "failure",
        error_category=None if is_valid else "validation_error",
        message=f"Imported OpenAPI definition v{defn.version} with {len(parsed['resources'])} operations.",
        details={
            "definition_id": str(defn.id),
            "checksum": parsed["checksum"],
            "validation_errors": errors,
        },
    )
    db.commit()
    db.refresh(defn)
    return _def_to_response(defn)


def list_definitions(
    db: Session, ctx: TenantContext, connection_id: uuid.UUID
) -> list[IntegrationDefinitionResponse]:
    _get_connection_or_404(db, ctx.organization_id, connection_id)
    rows = (
        db.execute(
            select(IntegrationDefinition)
            .where(
                IntegrationDefinition.connection_id == connection_id,
                IntegrationDefinition.organization_id == ctx.organization_id,
            )
            .order_by(IntegrationDefinition.version.desc())
        )
        .scalars()
        .all()
    )
    return [_def_to_response(r) for r in rows]


def activate_definition(
    db: Session,
    ctx: TenantContext,
    connection_id: uuid.UUID,
    definition_id: uuid.UUID,
) -> IntegrationDefinitionResponse:
    conn = _get_connection_or_404(db, ctx.organization_id, connection_id)
    defn = db.execute(
        select(IntegrationDefinition).where(
            IntegrationDefinition.id == definition_id,
            IntegrationDefinition.connection_id == conn.id,
            IntegrationDefinition.organization_id == ctx.organization_id,
        )
    ).scalar_one_or_none()
    if defn is None:
        raise NotFoundError("IntegrationDefinition", definition_id)

    if not defn.is_validated or defn.validation_errors:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="definition_not_validated",
            message="Integration definition cannot be activated until all validation errors are resolved.",
            details={"validation_errors": defn.validation_errors},
        )

    # Archive previous active definitions
    prev_active = (
        db.execute(
            select(IntegrationDefinition).where(
                IntegrationDefinition.connection_id == conn.id,
                IntegrationDefinition.status == "active",
            )
        )
        .scalars()
        .all()
    )
    for p in prev_active:
        p.status = "archived"

    defn.status = "active"
    conn.base_url = defn.base_url
    if conn.status == ConnectionStatus.DRAFT.value:
        conn.status = ConnectionStatus.ACTIVE.value

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connection_id=conn.id,
        operation="integration_definition.activate",
        result="success",
        message=f"Activated integration definition v{defn.version}.",
        details={"definition_id": str(defn.id), "version": defn.version},
    )
    db.commit()
    db.refresh(defn)
    return _def_to_response(defn)


def create_definition_from_adapter(
    db: Session,
    ctx: TenantContext,
    connection_id: uuid.UUID,
    *,
    activate: bool = True,
) -> IntegrationDefinitionResponse:
    conn = _get_connection_or_404(db, ctx.organization_id, connection_id)
    manifest = db.get(ConnectorManifest, conn.connector_manifest_id)
    adapter = (
        resolve_adapter_for_connector_key(manifest.connector_key)
        if manifest is not None
        else resolve_adapter_for_connector_key("generic-rest")
    )
    payload_dict = adapter.build_default_definition_payload(conn.base_url)
    payload = CreateIntegrationDefinitionRequest(**payload_dict)
    created = create_definition(db, ctx, connection_id, payload)
    if activate and created.is_validated:
        return activate_definition(db, ctx, connection_id, created.id)
    return created


def get_active_definition_or_400(
    db: Session, organization_id: uuid.UUID, connection_id: uuid.UUID
) -> IntegrationDefinition:
    defn = db.execute(
        select(IntegrationDefinition).where(
            IntegrationDefinition.organization_id == organization_id,
            IntegrationDefinition.connection_id == connection_id,
            IntegrationDefinition.status == "active",
        )
    ).scalar_one_or_none()
    if defn is None:
        raise RCHError(
            status_code=400,
            error_category="configuration_error",
            code="no_active_integration_definition",
            message="Connection does not have an active validated integration definition.",
            remediation="Create, validate, and activate an integration definition first.",
        )
    return defn


_ODOO_MODEL_TO_RESOURCE: dict[str, str] = {
    "product.product": "products",
    "stock.quant": "inventory",
    "stock.location": "locations",
    "res.partner": "vendors",
    "purchase.order": "purchase_orders",
    "stock.picking": "goods_receipts",
}

_PATH_TOKEN_TO_RESOURCE: tuple[tuple[str, str], ...] = (
    ("/objects/contacts", "contacts"),
    ("/properties/contacts", "contacts"),
    ("/objects/companies", "companies"),
    ("/properties/companies", "companies"),
    ("/objects/deals", "deals"),
    ("/properties/deals", "deals"),
    ("/objects/products", "products"),
    ("/properties/products", "products"),
    ("/objects/line_items", "line_items"),
    ("/properties/line_items", "line_items"),
    ("/resource/supplier", "vendors"),
    ("/resource/item", "products"),
    ("/resource/purchase%20order", "purchase_orders"),
    ("/resource/purchase order", "purchase_orders"),
    ("/resource/purchase%20receipt", "goods_receipts"),
    ("/resource/purchase receipt", "goods_receipts"),
    ("/api/customers", "customers"),
    ("/api/products", "products"),
    ("/api/inventory", "inventory"),
    ("/api/orders", "orders"),
    ("/api/reservations", "reservations"),
    ("/api/purchase-orders", "purchase_orders"),
)


def _classify_execution_operation(
    resource: dict[str, Any], connector_key: str
) -> str:
    """Classify the abstract operation ('read','list','create','update','delete','compensate') fail-closed."""
    res_name = str(resource.get("name") or "").strip().lower()
    method = str(resource.get("method") or "GET").strip().upper()
    path = str(resource.get("path") or "").strip().lower()
    extra = resource.get("extra") if isinstance(resource.get("extra"), dict) else {}

    if connector_key == "odoo-ims" and method == "POST" and (
        path == "/jsonrpc" or path.endswith("/jsonrpc")
    ):
        odoo_method = str(extra.get("odoo_method") or "").strip().lower()
        if odoo_method == "search_read":
            return "list"
        if odoo_method == "read":
            return "read"
        if odoo_method == "create":
            return "create"
        if odoo_method == "write":
            return "update"
        if odoo_method == "unlink":
            return "delete"
        raise RCHError(
            status_code=403,
            error_category="unsupported_capability",
            code="capability_write_not_supported",
            message=f"Unsupported or disallowed Odoo JSON-RPC method '{odoo_method or 'unknown'}'.",
        )

    protocol = str(resource.get("protocol") or "").strip().lower()
    if (connector_key in ("generic-graphql", "generic-soap") or protocol in ("graphql", "soap")) and method == "POST":
        op_type = str(resource.get("operation_type") or "").strip().lower()
        if op_type in ("read", "list", "create", "update", "delete"):
            return op_type
        if res_name.startswith(("list_", "discover_", "search_", "find_")):
            return "list"
        if res_name.startswith(("read_", "get_")):
            return "read"
        if res_name.startswith("update_"):
            return "update"
        if res_name.startswith("delete_"):
            return "delete"
        return "create"

    if method == "GET":
        if res_name.startswith("list_") or res_name.startswith("discover_"):
            return "list"
        return "read"
    if method == "DELETE":
        return "delete"
    if method in ("PUT", "PATCH"):
        return "update"
    if method == "POST":
        if res_name.startswith("compensate"):
            return "compensate"
        return "create"
    raise RCHError(
        status_code=403,
        error_category="unsupported_capability",
        code="capability_write_not_supported",
        message=f"HTTP method '{method}' is not permitted for outbound execution.",
    )


def _infer_canonical_resource(
    resource: dict[str, Any], adapter: ProviderAdapter
) -> str | None:
    if resource.get("canonical_resource"):
        return str(resource["canonical_resource"]).strip().lower()
    extra = resource.get("extra") if isinstance(resource.get("extra"), dict) else {}
    odoo_model = str(extra.get("odoo_model") or "").strip().lower()
    if odoo_model in _ODOO_MODEL_TO_RESOURCE:
        return _ODOO_MODEL_TO_RESOURCE[odoo_model]

    path = str(resource.get("path") or "").strip().lower()
    for token, canon in _PATH_TOKEN_TO_RESOURCE:
        if token in path:
            return canon

    res_name = str(resource.get("name") or "").strip().lower()
    spec_names = [r.name for r in adapter.provider_metadata().resources]
    for spec_name in spec_names:
        singular = spec_name[:-1] if spec_name.endswith("s") else spec_name
        if res_name == spec_name or res_name in (
            f"list_{spec_name}",
            f"get_{singular}",
            f"create_{singular}",
            f"update_{singular}",
            f"delete_{singular}",
            f"compensate_{singular}",
        ):
            return spec_name
    return None


def _enforce_execution_capabilities(
    *,
    conn: IntegrationConnection,
    manifest: ConnectorManifest | None,
    resource: dict[str, Any],
) -> ProviderAdapter:
    """Enforce fail-closed provider operation permissions before any outbound request."""
    if manifest is None:
        raise RCHError(
            status_code=403,
            error_category="unsupported_capability",
            code="unknown_connector_capability_blocked",
            message="Connection has no connector manifest; execution blocked fail-closed.",
        )

    connector_key = (manifest.connector_key or "").strip()
    registered = get_provider_adapter(connector_key)
    if registered is None:
        raise RCHError(
            status_code=403,
            error_category="unsupported_capability",
            code="unknown_connector_capability_blocked",
            message=f"Unknown connector key '{connector_key}' is not registered as a supported adapter.",
        )

    adapter = registered
    meta = adapter.provider_metadata()
    operation = _classify_execution_operation(resource, meta.adapter_key)
    canonical_resource = _infer_canonical_resource(resource, adapter)

    is_mutation = operation in ("create", "update", "delete", "compensate")
    if is_mutation:
        if canonical_resource is None:
            raise RCHError(
                status_code=403,
                error_category="unsupported_capability",
                code="capability_write_not_supported",
                message=(
                    f"Mutation operation '{operation}' on '{resource.get('name')}' cannot be mapped "
                    f"to an explicitly permitted resource on adapter '{meta.adapter_key}'."
                ),
            )
        if meta.system_category in GENERIC_SYSTEM_CATEGORIES:
            rw_caps = manifest.read_write_capabilities or {}
            cap_entry = rw_caps.get(canonical_resource)
            cap_flag = "write" if operation in ("create", "update") else operation
            if not isinstance(cap_entry, dict) or cap_entry.get(cap_flag) is not True:
                raise RCHError(
                    status_code=403,
                    error_category="unsupported_capability",
                    code="capability_write_not_supported",
                    message=(
                        f"Generic REST mutation '{operation}' on '{canonical_resource}' requires explicit "
                        f"'{cap_flag}=true' permission in the connector manifest."
                    ),
                )
        else:
            try:
                adapter.assert_operation_supported(canonical_resource, operation)
            except RCHError as exc:
                raise RCHError(
                    status_code=403,
                    error_category="unsupported_capability",
                    code="capability_write_not_supported",
                    message=exc.message,
                    remediation=exc.remediation,
                    details=exc.details,
                ) from exc
    elif canonical_resource is not None and meta.system_category not in GENERIC_SYSTEM_CATEGORIES:
        adapter.assert_operation_supported(canonical_resource, operation)

    # Also enforce manifest.read_write_capabilities when present for the resolved resource
    rw_caps = manifest.read_write_capabilities or {}
    if canonical_resource and canonical_resource in rw_caps:
        cap_entry = rw_caps[canonical_resource] or {}
        cap_flag = (
            "read"
            if operation in ("read", "list")
            else ("write" if operation in ("create", "update") else operation)
        )
        if cap_entry.get(cap_flag) is False:
            raise RCHError(
                status_code=403,
                error_category="unsupported_capability",
                code="capability_write_not_supported" if is_mutation else "capability_read_not_supported",
                message=f"Manifest disables '{cap_flag}' on resource '{canonical_resource}'.",
            )

    return adapter


def execute_connection_request(
    db: Session,
    ctx: TenantContext,
    connection_id: uuid.UUID,
    payload: ExecuteRequestInput,
    *,
    auth_headers: dict[str, str] | None = None,
    auth_query_params: dict[str, str] | None = None,
) -> ExecuteRequestResponse:
    conn = _get_connection_or_404(db, ctx.organization_id, connection_id)
    defn = get_active_definition_or_400(db, ctx.organization_id, conn.id)
    manifest = db.get(ConnectorManifest, conn.connector_manifest_id)

    resource = next(
        (r for r in defn.resources if r.get("name") == payload.resource_name),
        None,
    )
    if resource is None:
        raise NotFoundError("ResourceDefinition", payload.resource_name)

    adapter = _enforce_execution_capabilities(conn=conn, manifest=manifest, resource=resource)

    if auth_headers is None and auth_query_params is None:
        from app.modules.auth_manager.service import resolve_auth_material

        auth_headers, auth_query_params = resolve_auth_material(
            db,
            organization_id=ctx.organization_id,
            connection_id=conn.id,
            actor_user_id=ctx.user_id,
            auto_refresh=True,
        )

    try:
        result = execute_outbound_operation(
            connection_id=str(conn.id),
            base_url=defn.base_url,
            resource=resource,
            default_headers=defn.default_headers,
            default_query_params=defn.default_query_params,
            auth_headers=auth_headers,
            auth_query_params=auth_query_params,
            path_params=payload.path_params,
            query_params=payload.query_params,
            extra_headers=payload.headers,
            json_body=payload.json_body,
            pagination_rules=defn.pagination_rules,
            timeout_settings=defn.timeout_settings,
            rate_limit_settings=defn.rate_limit_settings,
            error_mappings=defn.error_mappings,
            max_response_bytes=conn.max_response_bytes,
            allow_test_provider_host=conn.is_test_provider,
            paginate=payload.paginate,
            max_pages_override=payload.max_pages,
            idempotency_key=payload.idempotency_key,
            adapter=adapter,
            extra_config=conn.extra_config,
        )
        record_audit_event(
            db,
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            connection_id=conn.id,
            operation=f"integration_engine.execute.{payload.resource_name}",
            result="success",
            message=f"Executed {resource['method']} {resource['path']} (pages={result['pages_fetched']}).",
            details={
                "status_code": result["status_code"],
                "pages_fetched": result["pages_fetched"],
                "items_count": len(result["items"]) if result["items"] is not None else None,
            },
        )
        db.commit()
        return ExecuteRequestResponse(**result)
    except RCHError as exc:
        record_audit_event(
            db,
            organization_id=ctx.organization_id,
            actor_user_id=ctx.user_id,
            connection_id=conn.id,
            operation=f"integration_engine.execute.{payload.resource_name}",
            result="failure",
            error_category=exc.error_category,
            message=exc.message,
            details={"code": exc.code, "details": exc.details},
        )
        db.commit()
        raise


def _adapter_to_summary(adapter: ProviderAdapter) -> ProviderAdapterSummaryResponse:
    meta = adapter.provider_metadata()
    return ProviderAdapterSummaryResponse(
        adapter_key=meta.adapter_key,
        provider_name=meta.provider_name,
        product_name=meta.product_name,
        system_category=meta.system_category.value,
        supported_versions=meta.supported_versions,
        adapter_version=meta.adapter_version,
        is_test_provider=meta.is_test_provider,
        implementation_stage=meta.implementation_stage.value,
        description=meta.description,
        supported_auth_methods=meta.supported_auth_methods,
        required_config_fields=[
            {
                "name": f.name,
                "field_type": f.field_type,
                "required": f.required,
                "description": f.description,
                "allowed_values": f.allowed_values,
            }
            for f in meta.required_config_fields
        ],
        optional_config_fields=[
            {
                "name": f.name,
                "field_type": f.field_type,
                "required": f.required,
                "description": f.description,
                "allowed_values": f.allowed_values,
            }
            for f in meta.optional_config_fields
        ],
        required_credential_fields_by_auth=meta.required_credential_fields_by_auth,
        required_scopes_or_permissions=meta.required_scopes_or_permissions,
        supported_read_operations=adapter.get_supported_read_operations(),
        supported_write_operations=adapter.get_supported_write_operations(),
        resources=[
            {
                "name": r.name,
                "canonical_entity_type": r.canonical_entity_type,
                "endpoint_path": r.endpoint_path,
                "read_operations": r.read_operations,
                "write_operations": r.write_operations,
                "supports_delete": r.supports_delete,
                "supports_compensation": r.supports_compensation,
                "required_permissions": r.required_permissions,
                "notes": r.notes,
            }
            for r in meta.resources
        ],
        pagination_strategies=meta.pagination_strategies,
        default_pagination_rules=meta.default_pagination_rules,
        supports_webhooks=meta.supports_webhooks,
        webhook_signature_header=meta.webhook_signature_header,
        supports_polling=meta.supports_polling,
        supports_token_refresh=meta.supports_token_refresh,
        supports_remote_revocation=meta.supports_remote_revocation,
        health_probe_path=meta.health_probe_path,
        known_restrictions=meta.known_restrictions,
        manifest_template=adapter.build_manifest_template(),
    )


def list_registered_adapters() -> list[ProviderAdapterSummaryResponse]:
    return [_adapter_to_summary(a) for a in list_provider_adapters()]


def get_adapter_readiness_report(adapter_key: str) -> dict[str, Any]:
    return evaluate_provider_readiness(adapter_key)


def validate_adapter_configuration(
    db: Session,
    ctx: TenantContext,
    adapter_key: str,
    payload: ValidateAdapterConfigRequest,
) -> ValidateAdapterConfigResponse:
    adapter = get_provider_adapter(adapter_key)
    if adapter is None:
        raise NotFoundError("ProviderAdapter", adapter_key)

    cfg_res = adapter.validate_configuration(
        base_url=payload.base_url,
        auth_method=payload.auth_method,
        extra_config=payload.extra_config,
        resolve_dns=payload.resolve_dns,
    )
    cred_valid: bool | None = None
    cred_errors: list[str] = []
    cred_warnings: list[str] = []
    cred_summary: dict[str, Any] | None = None

    if payload.credential_payload is not None:
        cred_res = adapter.validate_credentials(
            auth_method=payload.auth_method,
            credential_payload=payload.credential_payload,
            extra_config=payload.extra_config,
        )
        cred_valid = cred_res.valid
        cred_errors = cred_res.errors
        cred_warnings = cred_res.warnings
        cred_summary = cred_res.redacted_summary

    overall = cfg_res.valid and (cred_valid is not False)
    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        connector_id=adapter_key,
        operation="integration_adapter.validate_config",
        result="success" if overall else "failure",
        error_category=None if overall else "validation_error",
        message=f"Validated provider adapter configuration for '{adapter_key}' (valid={overall}).",
        details={
            "adapter_key": adapter_key,
            "configuration_valid": cfg_res.valid,
            "credentials_valid": cred_valid,
            "configuration_errors": cfg_res.errors,
            "credential_errors": cred_errors,
        },
    )
    db.commit()
    return ValidateAdapterConfigResponse(
        adapter_key=adapter_key,
        configuration_valid=cfg_res.valid,
        credentials_valid=cred_valid,
        overall_valid=overall,
        normalized_base_url=cfg_res.normalized_base_url,
        configuration_errors=cfg_res.errors,
        configuration_warnings=cfg_res.warnings,
        credential_errors=cred_errors,
        credential_warnings=cred_warnings,
        sanitized_extra_config=cfg_res.sanitized_extra_config,
        redacted_credential_summary=cred_summary,
    )
