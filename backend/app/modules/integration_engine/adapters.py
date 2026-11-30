"""Formal Provider Adapter Contract, Registry, and Provider Readiness Definitions.

This module establishes the Stage 1 & 2 provider adapter architecture for RCH:
- Separates provider-specific behavior from shared connector infrastructure
  (encryption, SSRF validation, HTTP transport, pagination runner, rate limiting,
  and audit logging remain in their canonical core/module services).
- Defines a consistent `ProviderAdapter` contract that every provider implements.
- Provides active production/test adapters for `generic-rest` and
  `generic-local-test-provider`.
- Defines formal Stage 2 readiness, configuration, authentication, capability,
  pagination, and error-normalization contracts for the Stage 3 target providers:
  - CRM: HubSpot (`hubspot-crm`)
  - IMS: Odoo (`odoo-ims`)
  - VMS: ERPNext (`erpnext-vms`)
  without fabricating live connectivity before Stage 3 implementation.
"""
from __future__ import annotations

import base64
import json
import os
import pathlib
import re
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from urllib.parse import urljoin
from xml.sax.saxutils import escape as xml_escape

import httpx

from app.core.errors import RCHError
from app.core.redaction import redact_data, redact_string
from app.modules.integration_engine.ssrf import validate_outbound_url


class SystemCategory(StrEnum):
    CRM = "crm"
    IMS = "ims"
    VMS = "vms"
    GENERIC_REST = "generic_rest"
    GENERIC_GRAPHQL = "generic_graphql"
    GENERIC_SOAP = "generic_soap"
    TEST_HARNESS = "test_harness"


GENERIC_SYSTEM_CATEGORIES = (
    SystemCategory.GENERIC_REST,
    SystemCategory.GENERIC_GRAPHQL,
    SystemCategory.GENERIC_SOAP,
)


class AdapterImplementationStage(StrEnum):
    IMPLEMENTED = "implemented"
    READINESS_DEFINED_STAGE3 = "readiness_defined_stage3"


@dataclass(frozen=True)
class ConfigFieldRequirement:
    name: str
    field_type: str
    required: bool
    description: str
    allowed_values: list[str] | None = None


@dataclass(frozen=True)
class ProviderResourceSpec:
    name: str
    canonical_entity_type: str
    endpoint_path: str
    read_operations: list[str]
    write_operations: list[str]
    supports_delete: bool = False
    supports_compensation: bool = False
    required_permissions: list[str] = field(default_factory=list)
    notes: str | None = None


@dataclass(frozen=True)
class ProviderAdapterMetadata:
    adapter_key: str
    provider_name: str
    product_name: str
    system_category: SystemCategory
    supported_versions: list[str]
    adapter_version: str
    is_test_provider: bool
    implementation_stage: AdapterImplementationStage
    description: str
    supported_auth_methods: list[str]
    required_config_fields: list[ConfigFieldRequirement]
    optional_config_fields: list[ConfigFieldRequirement]
    required_credential_fields_by_auth: dict[str, list[str]]
    required_scopes_or_permissions: list[str]
    resources: list[ProviderResourceSpec]
    pagination_strategies: list[str]
    default_pagination_rules: dict[str, Any]
    supports_webhooks: bool
    webhook_signature_header: str | None
    supports_polling: bool
    supports_token_refresh: bool
    supports_remote_revocation: bool
    health_probe_path: str
    known_restrictions: list[str]
    env_var_names: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ConfigValidationResult:
    valid: bool
    adapter_key: str
    normalized_base_url: str | None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    sanitized_extra_config: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CredentialValidationResult:
    valid: bool
    adapter_key: str
    auth_method: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    redacted_summary: dict[str, Any] = field(default_factory=dict)


class ProviderAdapter(ABC):
    """Formal contract that every provider adapter in RCH must implement."""

    @abstractmethod
    def provider_metadata(self) -> ProviderAdapterMetadata:
        """Return immutable provider identification, capability, and readiness metadata."""

    def adapter_key(self) -> str:
        return self.provider_metadata().adapter_key

    def get_supported_read_operations(self, resource_name: str | None = None) -> list[str]:
        meta = self.provider_metadata()
        if resource_name is None:
            ops: list[str] = []
            for r in meta.resources:
                for op in r.read_operations:
                    if op not in ops:
                        ops.append(op)
            return ops
        for r in meta.resources:
            if r.name == resource_name:
                return list(r.read_operations)
        return []

    def get_supported_write_operations(self, resource_name: str | None = None) -> list[str]:
        meta = self.provider_metadata()
        if resource_name is None:
            ops: list[str] = []
            for r in meta.resources:
                for op in r.write_operations:
                    if op not in ops:
                        ops.append(op)
            return ops
        for r in meta.resources:
            if r.name == resource_name:
                return list(r.write_operations)
        return []

    def assert_operation_supported(self, resource_name: str, operation: str) -> None:
        """Enforce capability-based operation support for a provider resource."""
        meta = self.provider_metadata()
        op_clean = operation.strip().lower()
        res_spec = next((r for r in meta.resources if r.name == resource_name), None)
        if res_spec is None:
            # Generic declarative adapters allow arbitrary user-defined resources
            if meta.system_category in GENERIC_SYSTEM_CATEGORIES:
                return
            raise RCHError(
                status_code=400,
                error_category="unsupported_capability",
                code="adapter_resource_not_supported",
                message=(
                    f"Provider adapter '{meta.adapter_key}' does not support resource "
                    f"'{resource_name}'."
                ),
                remediation=(
                    f"Supported resources for '{meta.adapter_key}': "
                    f"{[r.name for r in meta.resources]}."
                ),
                details={"adapter_key": meta.adapter_key, "resource_name": resource_name},
            )

        allowed_ops = {*res_spec.read_operations, *res_spec.write_operations}
        if res_spec.supports_delete:
            allowed_ops.add("delete")
        if res_spec.supports_compensation:
            allowed_ops.add("compensate")

        if op_clean not in allowed_ops:
            raise RCHError(
                status_code=400,
                error_category="unsupported_capability",
                code="adapter_operation_not_supported",
                message=(
                    f"Operation '{op_clean}' is not supported on resource '{resource_name}' "
                    f"by provider adapter '{meta.adapter_key}'."
                ),
                remediation=f"Allowed operations on '{resource_name}': {sorted(allowed_ops)}.",
                details={
                    "adapter_key": meta.adapter_key,
                    "resource_name": resource_name,
                    "operation": op_clean,
                    "supported_operations": sorted(allowed_ops),
                },
            )

    def validate_configuration(
        self,
        *,
        base_url: str,
        auth_method: str,
        extra_config: dict[str, Any] | None = None,
        resolve_dns: bool = False,
    ) -> ConfigValidationResult:
        """Validate base_url, auth_method, and provider-specific extra_config."""
        meta = self.provider_metadata()
        cfg = dict(extra_config or {})
        errors: list[str] = []
        warnings: list[str] = []
        normalized_url: str | None = None

        from app.core.config import get_settings

        allow_loopback = meta.is_test_provider or (
            meta.adapter_key == "odoo-ims"
            and cfg.get("hosting_type") == "self_hosted_community"
            and get_settings().rch_allow_loopback_test_provider
        )
        try:
            normalized_url = validate_outbound_url(
                base_url,
                allow_test_provider_host=allow_loopback,
                resolve_dns=resolve_dns,
            )
        except RCHError as exc:
            errors.append(exc.message)

        if auth_method not in meta.supported_auth_methods:
            errors.append(
                f"Authentication method '{auth_method}' is not supported by '{meta.adapter_key}'. "
                f"Supported: {meta.supported_auth_methods}."
            )

        for req_field in meta.required_config_fields:
            val = cfg.get(req_field.name)
            if val is None or (isinstance(val, str) and not val.strip()):
                errors.append(
                    f"Missing required provider configuration field '{req_field.name}': "
                    f"{req_field.description}"
                )
            elif req_field.allowed_values and str(val) not in req_field.allowed_values:
                errors.append(
                    f"Invalid value for '{req_field.name}': must be one of {req_field.allowed_values}."
                )

        extra_errors, extra_warnings = self._validate_provider_specific_config(
            base_url=base_url,
            auth_method=auth_method,
            extra_config=cfg,
        )
        errors.extend(extra_errors)
        warnings.extend(extra_warnings)

        return ConfigValidationResult(
            valid=len(errors) == 0,
            adapter_key=meta.adapter_key,
            normalized_base_url=normalized_url,
            errors=errors,
            warnings=warnings,
            sanitized_extra_config=redact_data(cfg),
        )

    def _validate_provider_specific_config(
        self,
        *,
        base_url: str,
        auth_method: str,
        extra_config: dict[str, Any],
    ) -> tuple[list[str], list[str]]:
        return [], []

    def validate_credentials(
        self,
        *,
        auth_method: str,
        credential_payload: dict[str, Any],
        extra_config: dict[str, Any] | None = None,
    ) -> CredentialValidationResult:
        """Validate credential fields for the provider without exposing secret values."""
        meta = self.provider_metadata()
        errors: list[str] = []
        warnings: list[str] = []

        if auth_method not in meta.supported_auth_methods:
            errors.append(
                f"Authentication method '{auth_method}' is not supported by '{meta.adapter_key}'."
            )
        else:
            req_fields = meta.required_credential_fields_by_auth.get(auth_method, [])
            for f_name in req_fields:
                val = credential_payload.get(f_name)
                if val is None or (isinstance(val, str) and not val.strip()):
                    errors.append(
                        f"Missing required credential field '{f_name}' for auth method '{auth_method}'."
                    )

        p_errors, p_warnings = self._validate_provider_specific_credentials(
            auth_method=auth_method,
            credential_payload=credential_payload,
            extra_config=extra_config or {},
        )
        errors.extend(p_errors)
        warnings.extend(p_warnings)

        safe_summary = {
            "provided_fields": sorted(
                k for k, v in credential_payload.items() if v is not None and v != ""
            ),
            "redacted_preview": redact_data(credential_payload),
        }
        return CredentialValidationResult(
            valid=len(errors) == 0,
            adapter_key=meta.adapter_key,
            auth_method=auth_method,
            errors=errors,
            warnings=warnings,
            redacted_summary=safe_summary,
        )

    def _validate_provider_specific_credentials(
        self,
        *,
        auth_method: str,
        credential_payload: dict[str, Any],
        extra_config: dict[str, Any],
    ) -> tuple[list[str], list[str]]:
        return [], []

    def build_auth_headers_and_query(
        self,
        *,
        auth_method: str,
        secrets_dict: dict[str, Any],
        metadata_safe: dict[str, Any],
        extra_config: dict[str, Any] | None = None,
    ) -> tuple[dict[str, str], dict[str, str]]:
        """Format provider-specific authentication headers and query parameters."""
        headers: dict[str, str] = {}
        query_params: dict[str, str] = {}

        if auth_method == "api_key":
            if metadata_safe.get("api_key_in") == "query":
                param_name = str(metadata_safe.get("api_key_query_param") or "api_key")
                query_params[param_name] = str(secrets_dict["api_key"])
            else:
                header_name = str(metadata_safe.get("api_key_header") or "X-API-Key")
                headers[header_name] = str(secrets_dict["api_key"])
        elif auth_method == "bearer_token":
            token = secrets_dict.get("bearer_token") or secrets_dict.get("api_key")
            headers["Authorization"] = f"Bearer {token}"
        elif auth_method == "basic":
            raw = f"{secrets_dict['username']}:{secrets_dict['password']}".encode("utf-8")
            headers["Authorization"] = f"Basic {base64.b64encode(raw).decode('ascii')}"
        elif auth_method in ("oauth2_auth_code_pkce", "oauth2_client_credentials"):
            headers["Authorization"] = f"Bearer {secrets_dict['access_token']}"

        return headers, query_params

    def resolve_health_probe_path(
        self,
        *,
        requested_probe_path: str | None = None,
        active_definition_resources: list[dict[str, Any]] | None = None,
    ) -> str:
        if requested_probe_path:
            return requested_probe_path
        meta = self.provider_metadata()
        if meta.health_probe_path and meta.system_category not in GENERIC_SYSTEM_CATEGORIES:
            return meta.health_probe_path
        if active_definition_resources:
            get_res = next(
                (r for r in active_definition_resources if r.get("method") == "GET"),
                None,
            )
            if get_res and get_res.get("path"):
                return str(get_res["path"])
        return meta.health_probe_path or "/health"

    def resolve_pagination_rules(
        self,
        *,
        definition_pagination_rules: dict[str, Any] | None = None,
        resource_override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        merged = dict(self.provider_metadata().default_pagination_rules)
        if definition_pagination_rules:
            merged.update(definition_pagination_rules)
        if resource_override:
            merged.update(resource_override)
        return merged

    def normalize_error(
        self,
        *,
        status_code: int,
        body_text: str,
        headers: dict[str, str],
        error_mappings: dict[str, str] | None = None,
    ) -> RCHError:
        """Normalize upstream provider HTTP errors into secret-redacted RCHError instances."""
        mappings = error_mappings or {}
        mapped_cat = mappings.get(str(status_code))
        safe_preview = redact_string(body_text[:500]) if body_text else ""
        meta = self.provider_metadata()

        provider_err = self._parse_provider_error_payload(
            status_code=status_code,
            body_text=body_text,
            headers=headers,
        )
        category = mapped_cat or provider_err.get("category")
        code = provider_err.get("code") or f"upstream_http_{status_code}"
        msg = redact_string(provider_err.get("message") or "")
        remediation = provider_err.get("remediation")

        if status_code == 401:
            return RCHError(
                status_code=502,
                error_category=category or "authentication_error",
                code=code,
                message=msg or f"Provider '{meta.provider_name}' rejected credentials (HTTP 401).",
                remediation=remediation
                or "Verify connection credentials, token expiry, and required scopes.",
                details={
                    "adapter_key": meta.adapter_key,
                    "upstream_status": 401,
                    "upstream_body": safe_preview,
                },
            )
        if status_code == 403:
            return RCHError(
                status_code=502,
                error_category=category or "authorization_error",
                code=code,
                message=msg
                or f"Provider '{meta.provider_name}' denied permission for this resource (HTTP 403).",
                remediation=remediation
                or f"Verify required scopes/permissions: {meta.required_scopes_or_permissions}.",
                details={
                    "adapter_key": meta.adapter_key,
                    "upstream_status": 403,
                    "upstream_body": safe_preview,
                },
            )
        if status_code == 429:
            retry_after = (
                headers.get("retry-after")
                or headers.get("Retry-After")
                or provider_err.get("retry_after")
            )
            return RCHError(
                status_code=429,
                error_category=category or "rate_limited",
                code="upstream_rate_limited",
                message=msg or f"Provider '{meta.provider_name}' rate-limited this request (HTTP 429).",
                remediation="Retry after the provider Retry-After window.",
                details={
                    "adapter_key": meta.adapter_key,
                    "upstream_status": 429,
                    "retry_after": str(retry_after) if retry_after is not None else None,
                    "upstream_body": safe_preview,
                },
            )
        if status_code == 404:
            return RCHError(
                status_code=502,
                error_category=category or "upstream_not_found",
                code=code,
                message=msg or f"Requested resource was not found on '{meta.provider_name}' (HTTP 404).",
                remediation=remediation or "Verify endpoint path, record identifier, or API version.",
                details={
                    "adapter_key": meta.adapter_key,
                    "upstream_status": 404,
                    "upstream_body": safe_preview,
                },
            )
        if 400 <= status_code < 500:
            return RCHError(
                status_code=502,
                error_category=category or "upstream_client_error",
                code=code,
                message=msg or f"Provider '{meta.provider_name}' returned client error HTTP {status_code}.",
                remediation=remediation
                or "Verify request parameters, resource path, and payload schema.",
                details={
                    "adapter_key": meta.adapter_key,
                    "upstream_status": status_code,
                    "upstream_body": safe_preview,
                },
            )
        return RCHError(
            status_code=502,
            error_category=category or "upstream_server_error",
            code=code,
            message=msg or f"Provider '{meta.provider_name}' returned server error HTTP {status_code}.",
            remediation=remediation
            or "Retry with backoff; if a write operation occurred, reconcile before retrying.",
            details={
                "adapter_key": meta.adapter_key,
                "upstream_status": status_code,
                "upstream_body": safe_preview,
            },
        )

    def _parse_provider_error_payload(
        self,
        *,
        status_code: int,
        body_text: str,
        headers: dict[str, str],
    ) -> dict[str, Any]:
        return {}

    def build_manifest_template(self) -> dict[str, Any]:
        """Build a ConnectorManifest registration payload from this adapter's metadata."""
        meta = self.provider_metadata()
        all_ops: list[str] = []
        resources_payload: list[dict[str, Any]] = []
        for r in meta.resources:
            ops = list(dict.fromkeys([*r.read_operations, *r.write_operations]))
            if r.supports_delete and "delete" not in ops:
                ops.append("delete")
            if r.supports_compensation and "compensate" not in ops:
                ops.append("compensate")
            for op in ops:
                if op not in all_ops:
                    all_ops.append(op)
            resources_payload.append(
                {
                    "name": r.name,
                    "operations": ops,
                    "supports_read": len(r.read_operations) > 0,
                    "supports_write": len(r.write_operations) > 0,
                    "supports_delete": r.supports_delete,
                    "supports_compensation": r.supports_compensation,
                    "notes": r.notes,
                }
            )
        return {
            "connector_key": meta.adapter_key,
            "provider_name": meta.provider_name,
            "product_name": meta.product_name,
            "product_version": meta.supported_versions[0] if meta.supported_versions else "1.0",
            "connector_version": meta.adapter_version,
            "is_test_provider": meta.is_test_provider,
            "description": meta.description,
            "auth_methods": meta.supported_auth_methods,
            "supported_resources": resources_payload,
            "supported_operations": all_ops or ["read", "list"],
            "pagination_capabilities": {
                "strategies": meta.pagination_strategies,
                "max_page_size": int(meta.default_pagination_rules.get("max_page_size", 200)),
                "default_page_size": int(meta.default_pagination_rules.get("default_page_size", 50)),
            },
            "webhook_capabilities": {
                "supported": meta.supports_webhooks,
                "signature_verification": bool(meta.webhook_signature_header),
                "signature_header": meta.webhook_signature_header,
                "event_types": [],
            },
            "polling_capabilities": {
                "supported": meta.supports_polling,
                "min_interval_seconds": 30,
                "supports_incremental_cursor": "cursor" in meta.pagination_strategies,
            },
            "rate_limit_behavior": {
                "requests_per_minute": 100,
                "burst_limit": 20,
                "respects_retry_after": True,
                "rate_limit_headers": ["Retry-After"],
            },
            "known_restrictions": meta.known_restrictions,
        }

    def build_default_definition_payload(self, base_url: str) -> dict[str, Any]:
        """Build a default IntegrationDefinition payload from this adapter's resource specs."""
        meta = self.provider_metadata()
        resources: list[dict[str, Any]] = []
        for r in meta.resources:
            if r.read_operations:
                resources.append(
                    {
                        "name": f"list_{r.name}",
                        "method": "GET",
                        "path": r.endpoint_path,
                        "query_params": ["limit", "cursor", "offset"],
                    }
                )
        return {
            "base_url": base_url,
            "default_headers": {},
            "default_query_params": {},
            "auth_reference": {"adapter_key": meta.adapter_key},
            "resources": resources or [{"name": "health", "method": "GET", "path": meta.health_probe_path}],
            "pagination_rules": dict(meta.default_pagination_rules),
            "timeout_settings": {"connect_seconds": 5.0, "read_seconds": 15.0, "write_seconds": 15.0},
            "rate_limit_settings": {"requests_per_minute": 100, "respect_retry_after": True},
            "error_mappings": {},
        }


# ============================================================================
# 1. Generic REST Provider Adapter (Implemented)
# ============================================================================


class GenericRestProviderAdapter(ProviderAdapter):
    def provider_metadata(self) -> ProviderAdapterMetadata:
        return ProviderAdapterMetadata(
            adapter_key="generic-rest",
            provider_name="Generic REST API Provider",
            product_name="Declarative REST / OpenAPI Connector",
            system_category=SystemCategory.GENERIC_REST,
            supported_versions=["OpenAPI 3.0", "OpenAPI 3.1", "REST/JSON"],
            adapter_version="1.0.0",
            is_test_provider=False,
            implementation_stage=AdapterImplementationStage.IMPLEMENTED,
            description=(
                "Vendor-neutral declarative REST adapter supporting custom JSON endpoints, "
                "OpenAPI 3.x import, cursor/offset/Link-header pagination, and standard auth schemes."
            ),
            supported_auth_methods=[
                "none",
                "api_key",
                "bearer_token",
                "basic",
                "oauth2_client_credentials",
                "oauth2_auth_code_pkce",
            ],
            required_config_fields=[],
            optional_config_fields=[
                ConfigFieldRequirement(
                    "health_check_method", "select", False, "HTTP method for the health check.",
                    ["GET", "HEAD", "POST"],
                ),
                ConfigFieldRequirement(
                    "health_check_path", "string", False, "Relative path to the provider health check.",
                ),
            ],
            required_credential_fields_by_auth={
                "none": [],
                "api_key": ["api_key"],
                "bearer_token": ["bearer_token"],
                "basic": ["username", "password"],
                "oauth2_client_credentials": ["client_id", "client_secret", "token_url"],
                "oauth2_auth_code_pkce": ["client_id", "authorize_url", "token_url", "redirect_uri"],
            },
            required_scopes_or_permissions=[],
            resources=[
                ProviderResourceSpec(
                    name="customers",
                    canonical_entity_type="customer",
                    endpoint_path="/api/customers",
                    read_operations=["read", "list"],
                    write_operations=["create", "update"],
                ),
                ProviderResourceSpec(
                    name="products",
                    canonical_entity_type="product",
                    endpoint_path="/api/products",
                    read_operations=["read", "list"],
                    write_operations=["create", "update"],
                ),
                ProviderResourceSpec(
                    name="inventory",
                    canonical_entity_type="inventory_balance",
                    endpoint_path="/api/inventory",
                    read_operations=["read", "list"],
                    write_operations=[],
                ),
                ProviderResourceSpec(
                    name="orders",
                    canonical_entity_type="sales_order",
                    endpoint_path="/api/orders",
                    read_operations=["read", "list"],
                    write_operations=["create", "update"],
                ),
            ],
            pagination_strategies=["cursor", "offset", "link_header", "none"],
            default_pagination_rules={
                "strategy": "cursor",
                "page_size_param": "limit",
                "default_page_size": 50,
                "max_page_size": 200,
                "cursor_param": "cursor",
                "cursor_response_path": "next_cursor",
                "offset_param": "offset",
                "items_path": "items",
                "max_pages": 20,
            },
            supports_webhooks=True,
            webhook_signature_header="X-Signature",
            supports_polling=True,
            supports_token_refresh=True,
            supports_remote_revocation=True,
            health_probe_path="/health",
            known_restrictions=["Production connections require public HTTPS endpoints."],
        )


def _extract_dot_path(data: Any, path: str) -> Any:
    if not path:
        return data
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _safe_parse_xml(xml_text: str) -> ET.Element:
    """Parse XML strictly rejecting DOCTYPE/ENTITY declarations to prevent XXE."""
    if re.search(r"<!\s*(DOCTYPE|ENTITY)\b", xml_text, flags=re.IGNORECASE):
        raise RCHError(
            status_code=502,
            error_category="malformed_response",
            code="unsafe_xml_payload",
            message="XML payload contains forbidden DOCTYPE or ENTITY declarations.",
        )
    try:
        return ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise RCHError(
            status_code=502,
            error_category="malformed_response",
            code="upstream_invalid_xml",
            message=f"External provider returned malformed XML: {exc}",
        ) from exc


def _strip_xml_ns(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def _xml_element_to_python(elem: ET.Element) -> Any:
    children = list(elem)
    if not children:
        text = (elem.text or "").strip()
        return text if text != "" else None
    grouped: dict[str, list[Any]] = {}
    for child in children:
        key = _strip_xml_ns(child.tag)
        grouped.setdefault(key, []).append(_xml_element_to_python(child))
    result: dict[str, Any] = {}
    for key, vals in grouped.items():
        result[key] = vals[0] if len(vals) == 1 else vals
    return result


def _dict_to_xml_fragments(payload: dict[str, Any]) -> str:
    parts: list[str] = []
    for k, v in payload.items():
        safe_tag = re.sub(r"[^A-Za-z0-9_.-]", "_", str(k))
        if isinstance(v, dict):
            parts.append(f"<{safe_tag}>{_dict_to_xml_fragments(v)}</{safe_tag}>")
        elif isinstance(v, list):
            for item in v:
                if isinstance(item, dict):
                    parts.append(f"<{safe_tag}>{_dict_to_xml_fragments(item)}</{safe_tag}>")
                else:
                    parts.append(f"<{safe_tag}>{xml_escape(str(item))}</{safe_tag}>")
        elif v is not None:
            parts.append(f"<{safe_tag}>{xml_escape(str(v))}</{safe_tag}>")
    return "".join(parts)


class GenericGraphQLProviderAdapter(ProviderAdapter):
    """Vendor-neutral declarative GraphQL adapter with introspection discovery and query/mutation execution."""

    def provider_metadata(self) -> ProviderAdapterMetadata:
        return ProviderAdapterMetadata(
            adapter_key="generic-graphql",
            provider_name="Generic GraphQL API Provider",
            product_name="Declarative GraphQL Connector",
            system_category=SystemCategory.GENERIC_GRAPHQL,
            supported_versions=["GraphQL June 2018", "GraphQL October 2021"],
            adapter_version="1.0.0",
            is_test_provider=False,
            implementation_stage=AdapterImplementationStage.IMPLEMENTED,
            description=(
                "Vendor-neutral GraphQL adapter supporting __schema introspection discovery, "
                "parameterized queries/mutations, cursor/offset variable pagination, and normalized error handling."
            ),
            supported_auth_methods=[
                "api_key",
                "bearer_token",
                "basic",
                "oauth2_client_credentials",
                "oauth2_auth_code_pkce",
            ],
            required_config_fields=[],
            optional_config_fields=[
                ConfigFieldRequirement(
                    name="graphql_path",
                    field_type="string",
                    required=False,
                    description="Relative GraphQL endpoint path (default '/graphql').",
                ),
            ],
            required_credential_fields_by_auth={
                "api_key": ["api_key"],
                "bearer_token": ["bearer_token"],
                "basic": ["username", "password"],
                "oauth2_client_credentials": ["client_id", "client_secret", "token_url"],
                "oauth2_auth_code_pkce": ["client_id", "authorize_url", "token_url", "redirect_uri"],
            },
            required_scopes_or_permissions=[],
            resources=[
                ProviderResourceSpec(
                    name="customers",
                    canonical_entity_type="customer",
                    endpoint_path="/graphql",
                    read_operations=["read", "list"],
                    write_operations=["create", "update"],
                ),
                ProviderResourceSpec(
                    name="products",
                    canonical_entity_type="product",
                    endpoint_path="/graphql",
                    read_operations=["read", "list"],
                    write_operations=["create", "update"],
                ),
                ProviderResourceSpec(
                    name="inventory",
                    canonical_entity_type="inventory_balance",
                    endpoint_path="/graphql",
                    read_operations=["read", "list"],
                    write_operations=[],
                ),
                ProviderResourceSpec(
                    name="orders",
                    canonical_entity_type="sales_order",
                    endpoint_path="/graphql",
                    read_operations=["read", "list"],
                    write_operations=["create", "update"],
                ),
            ],
            pagination_strategies=["cursor", "offset", "none"],
            default_pagination_rules={
                "strategy": "cursor",
                "page_size_param": "limit",
                "default_page_size": 50,
                "max_page_size": 200,
                "cursor_param": "cursor",
                "cursor_response_path": "next_cursor",
                "offset_param": "offset",
                "items_path": "items",
                "max_pages": 20,
            },
            supports_webhooks=True,
            webhook_signature_header="X-Signature",
            supports_polling=True,
            supports_token_refresh=True,
            supports_remote_revocation=True,
            health_probe_path="/graphql",
            known_restrictions=["Production connections require public HTTPS endpoints."],
        )

    def build_default_definition_payload(self, base_url: str) -> dict[str, Any]:
        meta = self.provider_metadata()
        resources = [
            {
                "name": f"list_{r.name}",
                "method": "POST",
                "path": "/graphql",
                "protocol": "graphql",
                "operation_name": r.name,
                "query_params": ["limit", "cursor", "offset"],
            }
            for r in meta.resources
        ]
        return {
            "base_url": base_url,
            "default_headers": {"Content-Type": "application/json"},
            "default_query_params": {},
            "auth_reference": {"adapter_key": meta.adapter_key},
            "resources": resources,
            "pagination_rules": dict(meta.default_pagination_rules),
            "timeout_settings": {"connect_seconds": 5.0, "read_seconds": 15.0, "write_seconds": 15.0},
            "rate_limit_settings": {"requests_per_minute": 100, "respect_retry_after": True},
            "error_mappings": {},
        }

    def execute_graphql_operation(
        self,
        *,
        base_url: str,
        resource: dict[str, Any],
        default_headers: dict[str, str],
        auth_headers: dict[str, str],
        auth_query_params: dict[str, str] | None,
        extra_config: dict[str, Any] | None,
        query_params: dict[str, Any],
        extra_headers: dict[str, str],
        json_body: dict[str, Any] | None,
        pagination_rules: dict[str, Any],
        timeout_settings: dict[str, Any],
        max_response_bytes: int,
        allow_test_provider_host: bool,
        error_mappings: dict[str, str],
        paginate: bool = False,
        max_pages_override: int | None = None,
    ) -> dict[str, Any]:
        graphql_path = str(
            resource.get("path")
            or (extra_config or {}).get("graphql_path")
            or "/graphql"
        )
        full_url = urljoin(base_url.rstrip("/") + "/", graphql_path.lstrip("/"))
        validated_url = validate_outbound_url(
            full_url,
            allow_test_provider_host=allow_test_provider_host,
            resolve_dns=True,
        )

        headers: dict[str, str] = {}
        headers.update(default_headers)
        headers.update(resource.get("headers") or {})
        headers.update(auth_headers)
        headers.update(extra_headers)
        headers.setdefault("Content-Type", "application/json")

        op_name = str(resource.get("operation_name") or resource.get("name") or "items")
        explicit_query = (json_body or {}).get("query") or resource.get("graphql_query")
        if not explicit_query:
            explicit_query = f"query ($limit: Int, $cursor: String, $offset: Int) {{ {op_name}(limit: $limit, cursor: $cursor, offset: $offset) {{ items next_cursor }} }}"

        base_variables: dict[str, Any] = {}
        if isinstance((json_body or {}).get("variables"), dict):
            base_variables.update((json_body or {})["variables"])
        elif json_body and "query" not in json_body:
            base_variables.update(json_body)
        base_variables.update(query_params)

        timeout = httpx.Timeout(
            connect=float(timeout_settings.get("connect_seconds", 5.0)),
            read=float(timeout_settings.get("read_seconds", 15.0)),
            write=float(timeout_settings.get("write_seconds", 15.0)),
            pool=5.0,
        )

        effective_pagination = dict(pagination_rules)
        if resource.get("pagination_override"):
            effective_pagination.update(resource["pagination_override"])
        strategy = str(effective_pagination.get("strategy", "none"))
        items_path = str(effective_pagination.get("items_path", "items"))
        cursor_param = str(effective_pagination.get("cursor_param", "cursor"))
        cursor_response_path = str(effective_pagination.get("cursor_response_path", "next_cursor"))
        offset_param = str(effective_pagination.get("offset_param", "offset"))
        page_size_param = str(effective_pagination.get("page_size_param", "limit"))
        default_page_size = int(effective_pagination.get("default_page_size", 50))
        max_pages = max_pages_override or int(effective_pagination.get("max_pages", 20))

        def _post_gql(variables: dict[str, Any]) -> tuple[int, Any, dict[str, str]]:
            payload_bytes = json.dumps({"query": explicit_query, "variables": variables}).encode("utf-8")
            try:
                with httpx.Client(timeout=timeout, follow_redirects=False) as client:
                    resp = client.post(
                        validated_url,
                        headers=headers,
                        params=auth_query_params or {},
                        content=payload_bytes,
                    )
            except httpx.TimeoutException as exc:
                raise RCHError(
                    status_code=504,
                    error_category="timeout",
                    code="upstream_timeout",
                    message=f"GraphQL request timed out: {exc}",
                ) from exc
            except httpx.HTTPError as exc:
                raise RCHError(
                    status_code=502,
                    error_category="network_error",
                    code="upstream_network_error",
                    message=f"Network error contacting GraphQL endpoint: {exc}",
                ) from exc

            if len(resp.content) > max_response_bytes:
                raise RCHError(
                    status_code=502,
                    error_category="response_too_large",
                    code="upstream_response_too_large",
                    message=f"GraphQL response exceeded {max_response_bytes} bytes.",
                )
            if resp.status_code >= 400:
                raise self.normalize_error(
                    status_code=resp.status_code,
                    body_text=resp.text[:500],
                    headers=dict(resp.headers),
                    error_mappings=error_mappings,
                )
            try:
                body = resp.json()
            except Exception as exc:
                raise RCHError(
                    status_code=502,
                    error_category="malformed_response",
                    code="upstream_invalid_json",
                    message="GraphQL endpoint returned invalid JSON.",
                ) from exc

            if isinstance(body, dict) and body.get("errors"):
                errs = body["errors"]
                first_msg = errs[0].get("message") if isinstance(errs, list) and errs and isinstance(errs[0], dict) else str(errs)
                raise RCHError(
                    status_code=502,
                    error_category="upstream_client_error",
                    code="upstream_graphql_error",
                    message=f"GraphQL provider returned error: {first_msg}",
                    details={"graphql_errors": errs[:5] if isinstance(errs, list) else errs},
                )
            return resp.status_code, body, redact_data(dict(resp.headers))

        def _unwrap_gql_op_payload(body: Any) -> Any:
            data_root = body.get("data") if isinstance(body, dict) else body
            if isinstance(data_root, dict):
                if op_name in data_root:
                    return data_root[op_name]
                if op_name.startswith("list_") and op_name[5:] in data_root:
                    return data_root[op_name[5:]]
                if len(data_root) == 1:
                    return next(iter(data_root.values()))
            return data_root

        if not paginate or strategy == "none":
            status_code, body, resp_headers = _post_gql(base_variables)
            op_payload = _unwrap_gql_op_payload(body)
            items = _extract_dot_path(op_payload, items_path) if isinstance(op_payload, dict) else (op_payload if isinstance(op_payload, list) else None)
            return {
                "status_code": status_code,
                "pages_fetched": 1,
                "items": items if isinstance(items, list) else None,
                "data": body,
                "headers_redacted": resp_headers,
            }

        all_items: list[Any] = []
        seen_cursors: set[str] = set()
        variables = dict(base_variables)
        variables.setdefault(page_size_param, default_page_size)
        offset = int(variables.get(offset_param, 0)) if strategy == "offset" else 0
        pages_fetched = 0
        last_status = 200
        last_body: Any = None
        last_headers: dict[str, str] = {}

        while pages_fetched < max_pages:
            if strategy == "offset":
                variables[offset_param] = offset
            last_status, last_body, last_headers = _post_gql(variables)
            pages_fetched += 1
            op_payload = _unwrap_gql_op_payload(last_body)
            page_items = (
                _extract_dot_path(op_payload, items_path)
                if isinstance(op_payload, dict)
                else (op_payload if isinstance(op_payload, list) else [])
            )
            if not isinstance(page_items, list):
                break
            all_items.extend(page_items)
            if strategy == "cursor":
                next_cursor = _extract_dot_path(op_payload, cursor_response_path) if isinstance(op_payload, dict) else None
                if not next_cursor or str(next_cursor) in seen_cursors:
                    break
                seen_cursors.add(str(next_cursor))
                variables[cursor_param] = str(next_cursor)
            elif strategy == "offset":
                page_size = int(variables.get(page_size_param, default_page_size))
                if len(page_items) < page_size:
                    break
                offset += len(page_items)
            else:
                break

        return {
            "status_code": last_status,
            "pages_fetched": pages_fetched,
            "items": all_items,
            "data": last_body,
            "headers_redacted": last_headers,
        }


class GenericSoapProviderAdapter(ProviderAdapter):
    """Vendor-neutral declarative SOAP/XML adapter with WSDL discovery, XXE-safe XML parsing, and Fault normalization."""

    def provider_metadata(self) -> ProviderAdapterMetadata:
        return ProviderAdapterMetadata(
            adapter_key="generic-soap",
            provider_name="Generic SOAP / XML API Provider",
            product_name="Declarative SOAP / WSDL Connector",
            system_category=SystemCategory.GENERIC_SOAP,
            supported_versions=["SOAP 1.1", "SOAP 1.2", "WSDL 1.1"],
            adapter_version="1.0.0",
            is_test_provider=False,
            implementation_stage=AdapterImplementationStage.IMPLEMENTED,
            description=(
                "Vendor-neutral SOAP/XML adapter supporting WSDL metadata discovery, "
                "XXE-safe envelope parsing, SOAP Fault normalization, and standard HTTP auth."
            ),
            supported_auth_methods=[
                "basic",
                "api_key",
                "bearer_token",
                "oauth2_client_credentials",
            ],
            required_config_fields=[],
            optional_config_fields=[
                ConfigFieldRequirement(
                    name="soap_path",
                    field_type="string",
                    required=False,
                    description="Relative SOAP endpoint path (default '/soap').",
                ),
                ConfigFieldRequirement(
                    name="wsdl_path",
                    field_type="string",
                    required=False,
                    description="Relative WSDL path (default '/soap?wsdl').",
                ),
                ConfigFieldRequirement(
                    name="soap_namespace",
                    field_type="string",
                    required=False,
                    description="Target XML namespace (default 'urn:rch:soap').",
                ),
            ],
            required_credential_fields_by_auth={
                "basic": ["username", "password"],
                "api_key": ["api_key"],
                "bearer_token": ["bearer_token"],
                "oauth2_client_credentials": ["client_id", "client_secret", "token_url"],
            },
            required_scopes_or_permissions=[],
            resources=[
                ProviderResourceSpec(
                    name="customers",
                    canonical_entity_type="customer",
                    endpoint_path="/soap",
                    read_operations=["read", "list"],
                    write_operations=["create", "update"],
                ),
                ProviderResourceSpec(
                    name="products",
                    canonical_entity_type="product",
                    endpoint_path="/soap",
                    read_operations=["read", "list"],
                    write_operations=["create", "update"],
                ),
                ProviderResourceSpec(
                    name="inventory",
                    canonical_entity_type="inventory_balance",
                    endpoint_path="/soap",
                    read_operations=["read", "list"],
                    write_operations=[],
                ),
                ProviderResourceSpec(
                    name="orders",
                    canonical_entity_type="sales_order",
                    endpoint_path="/soap",
                    read_operations=["read", "list"],
                    write_operations=["create", "update"],
                ),
            ],
            pagination_strategies=["offset", "none"],
            default_pagination_rules={
                "strategy": "none",
                "items_path": "items",
                "max_pages": 1,
            },
            supports_webhooks=False,
            webhook_signature_header=None,
            supports_polling=True,
            supports_token_refresh=True,
            supports_remote_revocation=False,
            health_probe_path="/soap?wsdl",
            known_restrictions=["Production connections require public HTTPS endpoints."],
        )

    def build_default_definition_payload(self, base_url: str) -> dict[str, Any]:
        meta = self.provider_metadata()
        resources = [
            {
                "name": f"list_{r.name}",
                "method": "POST",
                "path": "/soap",
                "protocol": "soap",
                "soap_action": f"List{r.name.capitalize()}",
            }
            for r in meta.resources
        ]
        return {
            "base_url": base_url,
            "default_headers": {"Content-Type": "text/xml; charset=utf-8"},
            "default_query_params": {},
            "auth_reference": {"adapter_key": meta.adapter_key},
            "resources": resources,
            "pagination_rules": dict(meta.default_pagination_rules),
            "timeout_settings": {"connect_seconds": 5.0, "read_seconds": 15.0, "write_seconds": 15.0},
            "rate_limit_settings": {"requests_per_minute": 60, "respect_retry_after": True},
            "error_mappings": {},
        }

    def execute_soap_operation(
        self,
        *,
        base_url: str,
        resource: dict[str, Any],
        default_headers: dict[str, str],
        auth_headers: dict[str, str],
        auth_query_params: dict[str, str] | None,
        extra_config: dict[str, Any] | None,
        query_params: dict[str, Any],
        extra_headers: dict[str, str],
        json_body: dict[str, Any] | None,
        timeout_settings: dict[str, Any],
        max_response_bytes: int,
        allow_test_provider_host: bool,
        error_mappings: dict[str, str],
    ) -> dict[str, Any]:
        soap_path = str(resource.get("path") or (extra_config or {}).get("soap_path") or "/soap")
        full_url = urljoin(base_url.rstrip("/") + "/", soap_path.lstrip("/"))
        validated_url = validate_outbound_url(
            full_url,
            allow_test_provider_host=allow_test_provider_host,
            resolve_dns=True,
        )

        namespace = str((extra_config or {}).get("soap_namespace") or "urn:rch:soap")
        soap_action = str(resource.get("soap_action") or resource.get("name") or "Execute")
        safe_op_tag = re.sub(r"[^A-Za-z0-9_.-]", "_", soap_action)
        body_payload = dict(query_params)
        if json_body:
            body_payload.update(json_body)

        envelope = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" '
            f'xmlns:ns="{xml_escape(namespace)}">'
            "<soapenv:Header/>"
            "<soapenv:Body>"
            f"<ns:{safe_op_tag}>{_dict_to_xml_fragments(body_payload)}</ns:{safe_op_tag}>"
            "</soapenv:Body>"
            "</soapenv:Envelope>"
        )

        headers: dict[str, str] = {}
        headers.update(default_headers)
        headers.update(resource.get("headers") or {})
        headers.update(auth_headers)
        headers.update(extra_headers)
        headers.setdefault("Content-Type", "text/xml; charset=utf-8")
        headers.setdefault("SOAPAction", f'"{soap_action}"')

        timeout = httpx.Timeout(
            connect=float(timeout_settings.get("connect_seconds", 5.0)),
            read=float(timeout_settings.get("read_seconds", 15.0)),
            write=float(timeout_settings.get("write_seconds", 15.0)),
            pool=5.0,
        )

        try:
            with httpx.Client(timeout=timeout, follow_redirects=False) as client:
                resp = client.post(
                    validated_url,
                    headers=headers,
                    params=auth_query_params or {},
                    content=envelope.encode("utf-8"),
                )
        except httpx.TimeoutException as exc:
            raise RCHError(
                status_code=504,
                error_category="timeout",
                code="upstream_timeout",
                message=f"SOAP request timed out: {exc}",
            ) from exc
        except httpx.HTTPError as exc:
            raise RCHError(
                status_code=502,
                error_category="network_error",
                code="upstream_network_error",
                message=f"Network error contacting SOAP endpoint: {exc}",
            ) from exc

        if len(resp.content) > max_response_bytes:
            raise RCHError(
                status_code=502,
                error_category="response_too_large",
                code="upstream_response_too_large",
                message=f"SOAP response exceeded {max_response_bytes} bytes.",
            )
        if resp.status_code >= 400 and "<Fault" not in resp.text and ":Fault" not in resp.text:
            raise self.normalize_error(
                status_code=resp.status_code,
                body_text=resp.text[:500],
                headers=dict(resp.headers),
                error_mappings=error_mappings,
            )

        root = _safe_parse_xml(resp.text)
        body_elem = next((el for el in root.iter() if _strip_xml_ns(el.tag) == "Body"), root)
        fault_elem = next((el for el in body_elem.iter() if _strip_xml_ns(el.tag) == "Fault"), None)
        if fault_elem is not None:
            fault_dict = _xml_element_to_python(fault_elem)
            fault_msg = (
                fault_dict.get("faultstring")
                or fault_dict.get("Reason")
                or str(fault_dict)
            ) if isinstance(fault_dict, dict) else str(fault_dict)
            raise RCHError(
                status_code=502,
                error_category="upstream_client_error",
                code="upstream_soap_fault",
                message=f"SOAP provider returned Fault: {fault_msg}",
                details={"soap_fault": fault_dict},
            )

        parsed_body = _xml_element_to_python(body_elem)
        items: list[Any] | None = None
        if isinstance(parsed_body, dict):
            # Unwrap single response wrapper element if present
            first_val = next(iter(parsed_body.values()), None) if len(parsed_body) == 1 else parsed_body
            if isinstance(first_val, dict):
                candidate = first_val.get("items") or first_val.get("item") or first_val.get("record")
                if isinstance(candidate, list):
                    items = candidate
                elif isinstance(candidate, dict):
                    items = [candidate]
            elif isinstance(first_val, list):
                items = first_val

        return {
            "status_code": resp.status_code,
            "pages_fetched": 1,
            "items": items,
            "data": parsed_body,
            "headers_redacted": redact_data(dict(resp.headers)),
        }


# ============================================================================
# 2. Local Test Provider Adapter (Implemented Non-Production Test Harness)
# ============================================================================


class LocalTestProviderAdapter(ProviderAdapter):
    def provider_metadata(self) -> ProviderAdapterMetadata:
        return ProviderAdapterMetadata(
            adapter_key="generic-local-test-provider",
            provider_name="RCH Local Test Harness (Non-Production)",
            product_name="Generic Local Test Provider",
            system_category=SystemCategory.TEST_HARNESS,
            supported_versions=["1.0"],
            adapter_version="1.0.0",
            is_test_provider=True,
            implementation_stage=AdapterImplementationStage.IMPLEMENTED,
            description=(
                "Non-production local test provider strictly for validating RCH connector, "
                "auth, discovery, sync, and workflow behaviors. Never a real external system."
            ),
            supported_auth_methods=[
                "oauth2_auth_code_pkce",
                "oauth2_client_credentials",
                "api_key",
                "bearer_token",
                "basic",
            ],
            required_config_fields=[],
            optional_config_fields=[],
            required_credential_fields_by_auth={
                "api_key": ["api_key"],
                "bearer_token": ["bearer_token"],
                "basic": ["username", "password"],
                "oauth2_client_credentials": ["client_id", "client_secret", "token_url"],
                "oauth2_auth_code_pkce": ["client_id", "authorize_url", "token_url", "redirect_uri"],
            },
            required_scopes_or_permissions=["read:all", "write:all"],
            resources=[
                ProviderResourceSpec(
                    name="customers",
                    canonical_entity_type="customer",
                    endpoint_path="/api/customers",
                    read_operations=["read", "list"],
                    write_operations=["create"],
                ),
                ProviderResourceSpec(
                    name="order_lines",
                    canonical_entity_type="sales_order_line",
                    endpoint_path="/api/order-lines",
                    read_operations=["read", "list"],
                    write_operations=[],
                    notes="Order detail lines are synchronized separately from CRM order headers.",
                ),
                ProviderResourceSpec(
                    name="vendors",
                    canonical_entity_type="vendor",
                    endpoint_path="/api/vendors",
                    read_operations=["read", "list"],
                    write_operations=[],
                    notes="Supplier records are read-only in the local test VMS surface.",
                ),
                ProviderResourceSpec(
                    name="products",
                    canonical_entity_type="product",
                    endpoint_path="/api/products",
                    read_operations=["read", "list"],
                    write_operations=[],
                ),
                ProviderResourceSpec(
                    name="inventory",
                    canonical_entity_type="inventory_balance",
                    endpoint_path="/api/inventory",
                    read_operations=["read", "list"],
                    write_operations=[],
                    notes="Read-only stock balances; reservations use reservations resource.",
                ),
                ProviderResourceSpec(
                    name="orders",
                    canonical_entity_type="sales_order",
                    endpoint_path="/api/orders",
                    read_operations=["read", "list"],
                    write_operations=["create"],
                ),
                ProviderResourceSpec(
                    name="reservations",
                    canonical_entity_type="reservation",
                    endpoint_path="/api/reservations",
                    read_operations=["read", "list"],
                    write_operations=["create"],
                    supports_delete=True,
                    supports_compensation=True,
                ),
                ProviderResourceSpec(
                    name="purchase_orders",
                    canonical_entity_type="purchase_order_reference",
                    endpoint_path="/api/purchase-orders",
                    read_operations=["read", "list"],
                    write_operations=["create"],
                ),
                ProviderResourceSpec(
                    name="goods_receipts",
                    canonical_entity_type="goods_receipt",
                    endpoint_path="/api/goods-receipts",
                    read_operations=["read", "list"],
                    write_operations=["create"],
                ),
                ProviderResourceSpec(
                    name="goods_receipt_lines",
                    canonical_entity_type="goods_receipt_line",
                    endpoint_path="/api/goods-receipt-lines",
                    read_operations=["read", "list"],
                    write_operations=[],
                    notes="Receipt line details are synchronized separately to support auditable inventory accounting.",
                ),
            ],
            pagination_strategies=["cursor", "offset"],
            default_pagination_rules={
                "strategy": "cursor",
                "page_size_param": "limit",
                "default_page_size": 50,
                "max_page_size": 200,
                "cursor_param": "cursor",
                "cursor_response_path": "next_cursor",
                "offset_param": "offset",
                "items_path": "items",
                "max_pages": 20,
            },
            supports_webhooks=True,
            webhook_signature_header="X-Test-Provider-Signature",
            supports_polling=True,
            supports_token_refresh=True,
            supports_remote_revocation=True,
            health_probe_path="/health",
            known_restrictions=[
                "Non-production local test provider only",
                "Inventory balances are read-only; reservations must target /api/reservations",
            ],
        )

    def build_default_definition_payload(self, base_url: str) -> dict[str, Any]:
        payload = super().build_default_definition_payload(base_url)
        payload["resources"].extend(
            [
                {"name": "create_reservation", "method": "POST", "path": "/api/reservations"},
                {"name": "get_reservation", "method": "GET", "path": "/api/reservations/{ext_id}"},
                {"name": "compensate_reservation", "method": "DELETE", "path": "/api/reservations/{ext_id}"},
                {"name": "create_purchase_order", "method": "POST", "path": "/api/purchase-orders"},
                {"name": "get_purchase_order", "method": "GET", "path": "/api/purchase-orders/{ext_id}"},
                {"name": "create_goods_receipt", "method": "POST", "path": "/api/goods-receipts"},
            ]
        )
        return payload


# ============================================================================
# 3. HubSpot CRM Provider Adapter (Stage 3A Implemented — Read-Only CRM v3)
# ============================================================================


class HubSpotCrmAdapter(ProviderAdapter):
    """HubSpot CRM v3 adapter supporting Service Key (Bearer) auth, CRM reads, associations, and discovery."""

    # Safe minimal default properties requested per object when none are specified
    DEFAULT_OBJECT_PROPERTIES: dict[str, list[str]] = {
        "contacts": ["email", "firstname", "lastname", "phone", "lifecyclestage", "hs_object_id"],
        "companies": ["name", "domain", "industry", "city", "country", "hs_object_id"],
        "deals": ["dealname", "amount", "dealstage", "pipeline", "closedate", "hs_object_id"],
        "products": ["name", "hs_sku", "price", "description", "hs_object_id"],
        "line_items": ["name", "hs_sku", "quantity", "price", "amount", "hs_product_id", "hs_object_id"],
    }

    ASSOCIATION_PATHS: dict[str, dict[str, str]] = {
        "deal_to_companies": {
            "from": "deals",
            "to": "companies",
            "path": "/crm/v4/objects/deals/{record_id}/associations/companies",
        },
        "deal_to_contacts": {
            "from": "deals",
            "to": "contacts",
            "path": "/crm/v4/objects/deals/{record_id}/associations/contacts",
        },
        "deal_to_line_items": {
            "from": "deals",
            "to": "line_items",
            "path": "/crm/v4/objects/deals/{record_id}/associations/line_items",
        },
        "line_item_to_products": {
            "from": "line_items",
            "to": "products",
            "path": "/crm/v4/objects/line_items/{record_id}/associations/products",
        },
    }

    def provider_metadata(self) -> ProviderAdapterMetadata:
        return ProviderAdapterMetadata(
            adapter_key="hubspot-crm",
            provider_name="HubSpot",
            product_name="HubSpot CRM API v3",
            system_category=SystemCategory.CRM,
            supported_versions=["v3"],
            adapter_version="1.0.0",
            is_test_provider=False,
            implementation_stage=AdapterImplementationStage.IMPLEMENTED,
            description=(
                "HubSpot CRM adapter supporting Service Key (Authorization: Bearer) authentication "
                "for Contacts, Companies, Deals, Products, Line Items, property discovery, "
                "cursor pagination, and v4 object associations (Stage 3A read operations)."
            ),
            supported_auth_methods=["bearer_token", "api_key", "oauth2_auth_code_pkce"],
            required_config_fields=[],
            optional_config_fields=[
                ConfigFieldRequirement(
                    name="portal_id",
                    field_type="string",
                    required=False,
                    description="Optional HubSpot Hub/Portal ID for account verification.",
                ),
                ConfigFieldRequirement(
                    name="deal_won_stage_id",
                    field_type="string",
                    required=False,
                    description="Deal pipeline stage ID for won deals (default: 'closedwon').",
                ),
            ],
            required_credential_fields_by_auth={
                "bearer_token": ["bearer_token"],
                "api_key": ["api_key"],
                "oauth2_auth_code_pkce": [
                    "client_id",
                    "client_secret",
                    "authorize_url",
                    "token_url",
                    "redirect_uri",
                ],
            },
            required_scopes_or_permissions=[
                "crm.objects.contacts.read",
                "crm.objects.companies.read",
                "crm.objects.deals.read",
                "crm.objects.line_items.read",
                "crm.objects.products.read",
                "crm.schemas.contacts.read",
                "crm.schemas.companies.read",
                "crm.schemas.deals.read",
            ],
            resources=[
                ProviderResourceSpec(
                    name="contacts",
                    canonical_entity_type="customer",
                    endpoint_path="/crm/v3/objects/contacts",
                    read_operations=["read", "list"],
                    write_operations=[],
                    required_permissions=["crm.objects.contacts.read"],
                    notes="Stage 3A implements read & list; write operations are not yet enabled.",
                ),
                ProviderResourceSpec(
                    name="companies",
                    canonical_entity_type="customer",
                    endpoint_path="/crm/v3/objects/companies",
                    read_operations=["read", "list"],
                    write_operations=[],
                    required_permissions=["crm.objects.companies.read"],
                    notes="Stage 3A implements read & list; write operations are not yet enabled.",
                ),
                ProviderResourceSpec(
                    name="deals",
                    canonical_entity_type="sales_order",
                    endpoint_path="/crm/v3/objects/deals",
                    read_operations=["read", "list"],
                    write_operations=[],
                    required_permissions=["crm.objects.deals.read"],
                    notes="Stage 3A implements read, list, and deal associations (companies, contacts, line_items).",
                ),
                ProviderResourceSpec(
                    name="products",
                    canonical_entity_type="product",
                    endpoint_path="/crm/v3/objects/products",
                    read_operations=["read", "list"],
                    write_operations=[],
                    required_permissions=["crm.objects.products.read"],
                    notes="Stage 3A implements read & list; requires crm.objects.products.read (or e-commerce scope).",
                ),
                ProviderResourceSpec(
                    name="line_items",
                    canonical_entity_type="sales_order_line",
                    endpoint_path="/crm/v3/objects/line_items",
                    read_operations=["read", "list"],
                    write_operations=[],
                    required_permissions=["crm.objects.line_items.read"],
                    notes="Stage 3A implements read, list, and line_item->product association.",
                ),
            ],
            pagination_strategies=["cursor"],
            default_pagination_rules={
                "strategy": "cursor",
                "page_size_param": "limit",
                "default_page_size": 50,
                "max_page_size": 100,
                "cursor_param": "after",
                "cursor_response_path": "paging.next.after",
                "items_path": "results",
                "max_pages": 50,
            },
            supports_webhooks=True,
            webhook_signature_header="X-HubSpot-Signature-v3",
            supports_polling=True,
            supports_token_refresh=True,
            supports_remote_revocation=False,
            health_probe_path="/crm/v3/objects/contacts?limit=1",
            known_restrictions=[
                "Legacy HubSpot hapikey query-parameter authentication was retired; Service Keys must use Authorization: Bearer <token>.",
                "Stage 3A enables read/list, property discovery, and associations only; CRM write operations are disabled until tested.",
                "HubSpot CRM Search API rate limit is 4 requests/second per authentication token.",
                "HubSpot webhooks require a public HTTPS endpoint and App ID / Client Secret for v3 signature verification.",
            ],
            env_var_names=["HUBSPOT_API_KEY"],
        )

    def build_default_definition_payload(self, base_url: str) -> dict[str, Any]:
        """Generate a complete HubSpot CRM v3 IntegrationDefinition covering reads, properties, and associations."""
        meta = self.provider_metadata()
        resources: list[dict[str, Any]] = []
        for obj_name in ("contacts", "companies", "deals", "products", "line_items"):
            props = ",".join(self.DEFAULT_OBJECT_PROPERTIES[obj_name])
            singular = {
                "contacts": "contact",
                "companies": "company",
                "deals": "deal",
                "products": "product",
                "line_items": "line_item",
            }[obj_name]
            resources.append(
                {
                    "name": f"list_{obj_name}",
                    "method": "GET",
                    "path": f"/crm/v3/objects/{obj_name}",
                    "default_query_params": {"properties": props},
                    "query_params": ["limit", "after", "properties"],
                }
            )
            resources.append(
                {
                    "name": f"get_{singular}",
                    "method": "GET",
                    "path": f"/crm/v3/objects/{obj_name}/{{record_id}}",
                    "default_query_params": {"properties": props},
                    "query_params": ["properties"],
                }
            )
            resources.append(
                {
                    "name": f"discover_{obj_name}_properties",
                    "method": "GET",
                    "path": f"/crm/v3/properties/{obj_name}",
                    "query_params": [],
                }
            )

        resources.extend(
            [
                {
                    "name": "list_deal_companies",
                    "method": "GET",
                    "path": "/crm/v4/objects/deals/{record_id}/associations/companies",
                    "query_params": ["limit", "after"],
                },
                {
                    "name": "list_deal_contacts",
                    "method": "GET",
                    "path": "/crm/v4/objects/deals/{record_id}/associations/contacts",
                    "query_params": ["limit", "after"],
                },
                {
                    "name": "list_deal_line_items",
                    "method": "GET",
                    "path": "/crm/v4/objects/deals/{record_id}/associations/line_items",
                    "query_params": ["limit", "after"],
                },
                {
                    "name": "list_line_item_products",
                    "method": "GET",
                    "path": "/crm/v4/objects/line_items/{record_id}/associations/products",
                    "query_params": ["limit", "after"],
                },
            ]
        )

        return {
            "base_url": base_url,
            "default_headers": {"Accept": "application/json"},
            "default_query_params": {},
            "auth_reference": {"adapter_key": meta.adapter_key},
            "resources": resources,
            "pagination_rules": dict(meta.default_pagination_rules),
            "timeout_settings": {"connect_seconds": 5.0, "read_seconds": 15.0, "write_seconds": 15.0},
            "rate_limit_settings": {"requests_per_minute": 100, "respect_retry_after": True},
            "error_mappings": {},
        }

    def _validate_provider_specific_config(
        self,
        *,
        base_url: str,
        auth_method: str,
        extra_config: dict[str, Any],
    ) -> tuple[list[str], list[str]]:
        errors: list[str] = []
        warnings: list[str] = []
        if "api.hubapi.com" not in base_url.lower() and "hubspot.com" not in base_url.lower():
            warnings.append(
                "HubSpot base_url normally targets 'https://api.hubapi.com' (or regional 'https://api.eu1.hubapi.com')."
            )
        if auth_method == "api_key":
            warnings.append(
                "HubSpot Service Key / Private App token will be sent via 'Authorization: Bearer <token>' header (query-param hapikey is deprecated)."
            )
        return errors, warnings

    def _validate_provider_specific_credentials(
        self,
        *,
        auth_method: str,
        credential_payload: dict[str, Any],
        extra_config: dict[str, Any],
    ) -> tuple[list[str], list[str]]:
        errors: list[str] = []
        warnings: list[str] = []
        if auth_method == "api_key" and credential_payload.get("api_key_in") == "query":
            errors.append(
                "HubSpot retired query-parameter API keys (?hapikey=). Use header-based Bearer token authentication."
            )
        return errors, warnings

    def build_auth_headers_and_query(
        self,
        *,
        auth_method: str,
        secrets_dict: dict[str, Any],
        metadata_safe: dict[str, Any],
        extra_config: dict[str, Any] | None = None,
    ) -> tuple[dict[str, str], dict[str, str]]:
        # HubSpot Private App Service Keys always use Authorization: Bearer <token>
        token = (
            secrets_dict.get("bearer_token")
            or secrets_dict.get("api_key")
            or secrets_dict.get("access_token")
        )
        if not token:
            raise RCHError(
                status_code=401,
                error_category="authentication_error",
                code="hubspot_missing_token",
                message="HubSpot credentials do not contain an active service key or OAuth access token.",
            )
        return {"Authorization": f"Bearer {token}"}, {}

    def _parse_provider_error_payload(
        self,
        *,
        status_code: int,
        body_text: str,
        headers: dict[str, str],
    ) -> dict[str, Any]:
        if not body_text:
            return {}
        try:
            data = json.loads(body_text)
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        hs_cat = str(data.get("category") or "").upper()
        msg = str(data.get("message") or "")
        cat_map = {
            "INVALID_AUTHENTICATION": "authentication_error",
            "EXPIRED_AUTHENTICATION": "authentication_error",
            "MISSING_SCOPES": "authorization_error",
            "RATE_LIMITS": "rate_limited",
            "VALIDATION_ERROR": "validation_error",
            "OBJECT_NOT_FOUND": "upstream_not_found",
            "CONFLICT": "conflict_error",
        }
        return {
            "category": cat_map.get(hs_cat),
            "code": f"hubspot_{hs_cat.lower()}" if hs_cat else None,
            "message": msg,
        }


# ============================================================================
# 4. Odoo IMS Provider Adapter (Stage 2 Readiness & Contract Definition)
# ============================================================================


class OdooImsAdapter(ProviderAdapter):
    """Formal adapter contract and Stage 3C read-only JSON-RPC IMS implementation for Odoo 18."""

    DEFAULT_MODEL_FIELDS: dict[str, list[str]] = {
        "product.product": [
            "id",
            "name",
            "default_code",
            "barcode",
            "type",
            "categ_id",
            "uom_id",
            "list_price",
            "standard_price",
            "active",
            "write_date",
        ],
        "stock.quant": [
            "id",
            "product_id",
            "location_id",
            "quantity",
            "reserved_quantity",
            "available_quantity",
            "company_id",
            "warehouse_id",
            "write_date",
        ],
        "stock.location": [
            "id",
            "name",
            "complete_name",
            "usage",
            "warehouse_id",
            "company_id",
            "active",
        ],
        "res.partner": [
            "id",
            "name",
            "supplier_rank",
            "email",
            "phone",
            "country_id",
            "active",
            "write_date",
        ],
        "purchase.order": [
            "id",
            "name",
            "partner_id",
            "date_order",
            "date_planned",
            "state",
            "company_id",
            "currency_id",
            "amount_total",
            "write_date",
        ],
        "stock.picking": [
            "id",
            "name",
            "origin",
            "partner_id",
            "picking_type_code",
            "location_id",
            "location_dest_id",
            "scheduled_date",
            "date_done",
            "state",
            "company_id",
            "write_date",
        ],
    }

    def provider_metadata(self) -> ProviderAdapterMetadata:
        return ProviderAdapterMetadata(
            adapter_key="odoo-ims",
            provider_name="Odoo",
            product_name="Odoo Inventory Management System (IMS)",
            system_category=SystemCategory.IMS,
            supported_versions=["16.0", "17.0", "18.0", "19.0"],
            adapter_version="1.0.0",
            is_test_provider=False,
            implementation_stage=AdapterImplementationStage.IMPLEMENTED,
            description=(
                "Odoo 18 Community IMS adapter using JSON-RPC (/jsonrpc common.login + object.execute_kw) "
                "for read-only Products, Inventory Quants, Locations, Vendors, Purchase Orders, and Goods Receipts."
            ),
            supported_auth_methods=["api_key", "basic"],
            required_config_fields=[
                ConfigFieldRequirement(
                    name="database",
                    field_type="string",
                    required=True,
                    description="Odoo PostgreSQL database name for the target instance.",
                ),
                ConfigFieldRequirement(
                    name="hosting_type",
                    field_type="string",
                    required=True,
                    description="Odoo hosting environment (Odoo Online requires Custom plan for external API access).",
                    allowed_values=[
                        "odoo_online_custom",
                        "odoo_sh",
                        "self_hosted_enterprise",
                        "self_hosted_community",
                    ],
                ),
            ],
            optional_config_fields=[
                ConfigFieldRequirement(
                    name="odoo_version",
                    field_type="string",
                    required=False,
                    description="Target Odoo major version (e.g., '17.0', '18.0').",
                ),
                ConfigFieldRequirement(
                    name="protocol",
                    field_type="string",
                    required=False,
                    description="API protocol ('jsonrpc' for Odoo 16-18).",
                    allowed_values=["jsonrpc"],
                ),
            ],
            required_credential_fields_by_auth={
                "api_key": ["username", "api_key"],
                "basic": ["username", "password"],
            },
            required_scopes_or_permissions=[
                "stock.group_stock_user",
                "purchase.group_purchase_user",
                "product.product (read)",
                "stock.quant (read)",
                "stock.location (read)",
                "res.partner (read)",
                "purchase.order (read)",
                "stock.picking (read)",
            ],
            resources=[
                ProviderResourceSpec(
                    name="products",
                    canonical_entity_type="product",
                    endpoint_path="/jsonrpc#product.product",
                    read_operations=["read", "list"],
                    write_operations=[],
                    required_permissions=["product.product:read"],
                    notes="Maps to Odoo model 'product.product'. Stage 3C enables read & list only.",
                ),
                ProviderResourceSpec(
                    name="inventory",
                    canonical_entity_type="inventory_balance",
                    endpoint_path="/jsonrpc#stock.quant",
                    read_operations=["read", "list"],
                    write_operations=[],
                    required_permissions=["stock.quant:read"],
                    notes="Maps to Odoo model 'stock.quant' filtered to internal locations with available_quantity.",
                ),
                ProviderResourceSpec(
                    name="locations",
                    canonical_entity_type="inventory_location",
                    endpoint_path="/jsonrpc#stock.location",
                    read_operations=["list"],
                    write_operations=[],
                    required_permissions=["stock.location:read"],
                    notes="Maps to Odoo model 'stock.location' (usage='internal').",
                ),
                ProviderResourceSpec(
                    name="vendors",
                    canonical_entity_type="vendor",
                    endpoint_path="/jsonrpc#res.partner",
                    read_operations=["read", "list"],
                    write_operations=[],
                    required_permissions=["res.partner:read"],
                    notes="Maps to Odoo model 'res.partner' filtered by supplier_rank > 0.",
                ),
                ProviderResourceSpec(
                    name="purchase_orders",
                    canonical_entity_type="purchase_order_reference",
                    endpoint_path="/jsonrpc#purchase.order",
                    read_operations=["read", "list"],
                    write_operations=[],
                    required_permissions=["purchase.order:read"],
                    notes="Maps to Odoo model 'purchase.order'. Stage 3C enables read & list only.",
                ),
                ProviderResourceSpec(
                    name="goods_receipts",
                    canonical_entity_type="goods_receipt",
                    endpoint_path="/jsonrpc#stock.picking",
                    read_operations=["read", "list"],
                    write_operations=[],
                    required_permissions=["stock.picking:read"],
                    notes="Maps to Odoo incoming 'stock.picking' (picking_type_code='incoming').",
                ),
            ],
            pagination_strategies=["offset"],
            default_pagination_rules={
                "strategy": "offset",
                "page_size_param": "limit",
                "default_page_size": 50,
                "max_page_size": 500,
                "offset_param": "offset",
                "items_path": "result",
                "max_pages": 50,
            },
            supports_webhooks=False,
            webhook_signature_header=None,
            supports_polling=True,
            supports_token_refresh=False,
            supports_remote_revocation=False,
            health_probe_path="/jsonrpc",
            known_restrictions=[
                "Odoo Online 'One App Free' and 'Standard' plans do NOT permit external API access; 'Custom' plan, Odoo.sh, or self-hosted Odoo is required.",
                "Odoo JSON-RPC requires database name, user login, and user API key (or password).",
                "Odoo 18 Community does not natively provide outbound HMAC-signed webhook subscriptions; scheduled polling is the default synchronization mechanism.",
                "Stage 3C enables read & list operations only; write, reservation, and stock receipt validation operations remain disabled.",
            ],
            env_var_names=["ODOO_API_KEY", "ODOO_URL", "ODOO_DB", "ODOO_USERNAME"],
        )

    def build_auth_headers_and_query(
        self,
        *,
        auth_method: str,
        secrets_dict: dict[str, Any],
        metadata_safe: dict[str, Any],
        extra_config: dict[str, Any] | None = None,
    ) -> tuple[dict[str, str], dict[str, str]]:
        username = secrets_dict.get("username") or metadata_safe.get("username")
        secret = secrets_dict.get("api_key") or secrets_dict.get("password")
        db_name = (extra_config or {}).get("database") or metadata_safe.get("database") or ""
        if not username or not secret:
            raise RCHError(
                status_code=401,
                error_category="authentication_error",
                code="odoo_missing_credentials",
                message="Odoo authentication requires both username and api_key (or password).",
            )
        headers = {
            "X-Odoo-Username": str(username),
            "X-Odoo-Api-Key": str(secret),
        }
        if db_name:
            headers["X-Odoo-Database"] = str(db_name)
        return headers, {}

    def build_default_definition_payload(self, base_url: str) -> dict[str, Any]:
        """Generate a read-only Odoo 18 JSON-RPC IntegrationDefinition."""
        meta = self.provider_metadata()
        specs = [
            ("list_products", "get_product", "product.product", [], False),
            ("list_inventory", "get_inventory", "stock.quant", [["location_id.usage", "=", "internal"]], True),
            ("list_locations", None, "stock.location", [["usage", "=", "internal"]], False),
            ("list_vendors", "get_vendor", "res.partner", [["supplier_rank", ">", 0]], False),
            ("list_purchase_orders", "get_purchase_order", "purchase.order", [], False),
            ("list_goods_receipts", "get_goods_receipt", "stock.picking", [["picking_type_code", "=", "incoming"]], False),
        ]
        resources: list[dict[str, Any]] = []
        for list_name, get_name, model, domain, compute_avail in specs:
            fields = self.DEFAULT_MODEL_FIELDS[model]
            resources.append(
                {
                    "name": list_name,
                    "method": "POST",
                    "path": "/jsonrpc",
                    "query_params": ["limit", "offset"],
                    "extra": {
                        "odoo_model": model,
                        "odoo_method": "search_read",
                        "odoo_domain": domain,
                        "fields": fields,
                        "compute_available_qty": compute_avail,
                    },
                }
            )
            if get_name:
                resources.append(
                    {
                        "name": get_name,
                        "method": "POST",
                        "path": "/jsonrpc",
                        "query_params": [],
                        "extra": {
                            "odoo_model": model,
                            "odoo_method": "read",
                            "fields": fields,
                            "compute_available_qty": compute_avail,
                        },
                    }
                )

        return {
            "base_url": base_url,
            "default_headers": {"Content-Type": "application/json", "Accept": "application/json"},
            "default_query_params": {},
            "auth_reference": {"adapter_key": meta.adapter_key},
            "resources": resources,
            "pagination_rules": dict(meta.default_pagination_rules),
            "timeout_settings": {"connect_seconds": 5.0, "read_seconds": 20.0, "write_seconds": 20.0},
            "rate_limit_settings": {"requests_per_minute": 120},
            "error_mappings": {
                "401": "authentication_error",
                "403": "authorization_error",
                "404": "upstream_not_found",
                "429": "rate_limited",
            },
            "max_response_bytes": 2_097_152,
        }

    @staticmethod
    def _post_jsonrpc(
        *,
        client: httpx.Client,
        endpoint_url: str,
        service: str,
        method: str,
        args: list[Any],
        max_response_bytes: int,
        adapter: OdooImsAdapter,
    ) -> tuple[int, Any]:
        payload = {
            "jsonrpc": "2.0",
            "method": "call",
            "params": {"service": service, "method": method, "args": args},
            "id": 1,
        }
        try:
            resp = client.post(
                endpoint_url,
                json=payload,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
        except httpx.TimeoutException as exc:
            raise RCHError(
                status_code=504,
                error_category="timeout",
                code="odoo_timeout",
                message="Odoo JSON-RPC request timed out.",
                remediation="Retry with a smaller page size or check Odoo instance responsiveness.",
            ) from exc
        except httpx.HTTPError as exc:
            raise RCHError(
                status_code=502,
                error_category="network_error",
                code="odoo_network_error",
                message=f"Network error contacting Odoo instance: {exc}",
            ) from exc

        if len(resp.content) > max_response_bytes:
            raise RCHError(
                status_code=502,
                error_category="malformed_response",
                code="response_too_large",
                message="Odoo JSON-RPC response exceeded max allowed bytes.",
            )

        if resp.status_code >= 400:
            raise adapter.normalize_error(
                status_code=resp.status_code,
                body_text=resp.text[:500] if resp.text else "",
                headers={k: v for k, v in resp.headers.items()},
            )

        try:
            data = resp.json()
        except Exception as exc:
            raise RCHError(
                status_code=502,
                error_category="malformed_response",
                code="odoo_invalid_json",
                message="Odoo returned malformed JSON-RPC payload.",
            ) from exc

        if not isinstance(data, dict):
            raise RCHError(
                status_code=502,
                error_category="malformed_response",
                code="odoo_invalid_jsonrpc_envelope",
                message="Odoo JSON-RPC response was not a JSON object.",
            )

        if "error" in data and data["error"] is not None:
            parsed = adapter._parse_provider_error_payload(
                status_code=502,
                body_text=json.dumps(data),
                headers={},
            )
            cat = parsed.get("category") or "upstream_server_error"
            code = parsed.get("code") or "odoo_jsonrpc_error"
            msg = parsed.get("message") or "Odoo JSON-RPC call failed."
            raise RCHError(
                status_code=502,
                error_category=cat,
                code=code,
                message=msg,
                details={"upstream_status": resp.status_code},
            )

        return resp.status_code, data.get("result")

    def _authenticate_jsonrpc(
        self,
        *,
        client: httpx.Client,
        endpoint_url: str,
        database: str,
        username: str,
        api_key: str,
        max_response_bytes: int,
    ) -> int:
        _, uid = self._post_jsonrpc(
            client=client,
            endpoint_url=endpoint_url,
            service="common",
            method="login",
            args=[database, username, api_key],
            max_response_bytes=max_response_bytes,
            adapter=self,
        )
        if not uid or isinstance(uid, bool):
            raise RCHError(
                status_code=502,
                error_category="authentication_error",
                code="odoo_access_denied",
                message="Odoo rejected database, username, or API key.",
                remediation="Verify Odoo database name, user login, and API key.",
            )
        return int(uid)

    def execute_health_check(
        self,
        *,
        base_url: str,
        auth_headers: dict[str, str],
        extra_config: dict[str, Any] | None,
        timeout_seconds: float,
        allow_test_provider_host: bool,
    ) -> tuple[bool, int, str | None, str]:
        from app.modules.integration_engine.ssrf import validate_outbound_url

        database = str((extra_config or {}).get("database") or auth_headers.get("X-Odoo-Database") or "").strip()
        username = str(auth_headers.get("X-Odoo-Username") or "").strip()
        api_key = str(auth_headers.get("X-Odoo-Api-Key") or "").strip()
        if not database or not username or not api_key:
            raise RCHError(
                status_code=400,
                error_category="configuration_error",
                code="odoo_missing_config_or_credentials",
                message="Odoo health check requires database name, username, and API key.",
            )
        endpoint_url = validate_outbound_url(
            base_url.rstrip("/") + "/jsonrpc",
            allow_test_provider_host=allow_test_provider_host,
            resolve_dns=True,
        )
        with httpx.Client(timeout=httpx.Timeout(timeout_seconds), follow_redirects=False) as client:
            uid = self._authenticate_jsonrpc(
                client=client,
                endpoint_url=endpoint_url,
                database=database,
                username=username,
                api_key=api_key,
                max_response_bytes=1_048_576,
            )
        return True, 200, None, f"Connected (uid={uid})"

    def execute_jsonrpc_operation(
        self,
        *,
        base_url: str,
        resource: dict[str, Any],
        auth_headers: dict[str, str],
        extra_config: dict[str, Any] | None,
        path_params: dict[str, Any],
        query_params: dict[str, Any],
        pagination_rules: dict[str, Any],
        timeout_settings: dict[str, Any],
        max_response_bytes: int,
        allow_test_provider_host: bool,
        paginate: bool,
        max_pages_override: int | None,
    ) -> dict[str, Any]:
        from app.core.telemetry import get_correlation_id
        from app.modules.integration_engine.ssrf import validate_outbound_url

        database = str((extra_config or {}).get("database") or auth_headers.get("X-Odoo-Database") or "").strip()
        username = str(auth_headers.get("X-Odoo-Username") or "").strip()
        api_key = str(auth_headers.get("X-Odoo-Api-Key") or "").strip()
        if not database or not username or not api_key:
            raise RCHError(
                status_code=400,
                error_category="configuration_error",
                code="odoo_missing_config_or_credentials",
                message="Odoo execution requires database name, username, and API key.",
            )

        endpoint_url = validate_outbound_url(
            base_url.rstrip("/") + "/jsonrpc",
            allow_test_provider_host=allow_test_provider_host,
            resolve_dns=True,
        )
        extra = resource.get("extra") or {}
        model = str(extra.get("odoo_model") or "product.product")
        rpc_method = str(extra.get("odoo_method") or "search_read")
        domain = list(extra.get("odoo_domain") or [])
        fields = list(query_params.get("fields") or extra.get("fields") or self.DEFAULT_MODEL_FIELDS.get(model, ["id", "name"]))
        compute_avail = bool(extra.get("compute_available_qty", False))

        connect_s = float(timeout_settings.get("connect_seconds", 5.0))
        read_s = float(timeout_settings.get("read_seconds", 20.0))
        timeout = httpx.Timeout(connect=connect_s, read=read_s, write=read_s, pool=connect_s)

        def _enrich_records(records: list[Any]) -> list[Any]:
            if not compute_avail:
                return records
            enriched: list[Any] = []
            for row in records:
                if isinstance(row, dict):
                    item = dict(row)
                    if "available_quantity" not in item or item["available_quantity"] is None:
                        qty = float(item.get("quantity") or 0.0)
                        res_qty = float(item.get("reserved_quantity") or 0.0)
                        item["available_quantity"] = max(0.0, qty - res_qty)
                    enriched.append(item)
                else:
                    enriched.append(row)
            return enriched

        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            uid = self._authenticate_jsonrpc(
                client=client,
                endpoint_url=endpoint_url,
                database=database,
                username=username,
                api_key=api_key,
                max_response_bytes=max_response_bytes,
            )

            if rpc_method == "read":
                raw_id = path_params.get("record_id") or query_params.get("record_id")
                if raw_id is None or str(raw_id).strip() == "":
                    raise RCHError(
                        status_code=400,
                        error_category="validation_error",
                        code="missing_record_id",
                        message="Odoo read operation requires record_id.",
                    )
                try:
                    rec_id = int(str(raw_id).strip())
                except ValueError as exc:
                    raise RCHError(
                        status_code=400,
                        error_category="validation_error",
                        code="invalid_record_id",
                        message="Odoo record_id must be an integer.",
                    ) from exc
                status, res = self._post_jsonrpc(
                    client=client,
                    endpoint_url=endpoint_url,
                    service="object",
                    method="execute_kw",
                    args=[database, uid, api_key, model, "read", [[rec_id]], {"fields": fields}],
                    max_response_bytes=max_response_bytes,
                    adapter=self,
                )
                rows = _enrich_records(res if isinstance(res, list) else [])
                return {
                    "status_code": status,
                    "pages_fetched": 1,
                    "items": rows,
                    "data": rows[0] if rows else None,
                    "headers_redacted": {},
                    "correlation_id": get_correlation_id(),
                }

            # search_read with optional offset pagination
            default_page_size = int(pagination_rules.get("default_page_size", 50))
            max_page_size = int(pagination_rules.get("max_page_size", 500))
            page_size = min(max(1, int(query_params.get("limit", default_page_size))), max_page_size)
            offset = max(0, int(query_params.get("offset", 0)))
            max_pages = max_pages_override or int(pagination_rules.get("max_pages", 20))
            if not paginate:
                max_pages = 1

            all_items: list[Any] = []
            pages_fetched = 0
            last_status = 200
            while pages_fetched < max_pages:
                try:
                    last_status, res = self._post_jsonrpc(
                        client=client,
                        endpoint_url=endpoint_url,
                        service="object",
                        method="execute_kw",
                        args=[
                            database,
                            uid,
                            api_key,
                            model,
                            "search_read",
                            [domain],
                            {"fields": fields, "limit": page_size, "offset": offset},
                        ],
                        max_response_bytes=max_response_bytes,
                        adapter=self,
                    )
                except RCHError as exc:
                    # Graceful fallback if an optional field doesn't exist in this Odoo DB
                    if "Invalid field" in exc.message and fields != ["id", "name"]:
                        fields = ["id", "name"]
                        continue
                    raise
                pages_fetched += 1
                page_rows = _enrich_records(res if isinstance(res, list) else [])
                all_items.extend(page_rows)
                if len(page_rows) < page_size:
                    break
                offset += len(page_rows)

            return {
                "status_code": last_status,
                "pages_fetched": pages_fetched,
                "items": all_items,
                "data": all_items,
                "headers_redacted": {},
                "correlation_id": get_correlation_id(),
            }

    def _validate_provider_specific_config(
        self,
        *,
        base_url: str,
        auth_method: str,
        extra_config: dict[str, Any],
    ) -> tuple[list[str], list[str]]:
        errors: list[str] = []
        warnings: list[str] = []
        hosting = str(extra_config.get("hosting_type") or "")
        if hosting in ("odoo_online_standard", "odoo_online_free"):
            errors.append(
                "Odoo Online Standard / One-App-Free plans block external API calls. "
                "Upgrade to Odoo Online Custom plan or use Odoo.sh / self-hosted Odoo."
            )
        return errors, warnings

    def _parse_provider_error_payload(
        self,
        *,
        status_code: int,
        body_text: str,
        headers: dict[str, str],
    ) -> dict[str, Any]:
        if not body_text:
            return {}
        try:
            data = json.loads(body_text)
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        err_obj = data.get("error") if isinstance(data.get("error"), dict) else data
        err_data = err_obj.get("data") if isinstance(err_obj.get("data"), dict) else {}
        exc_name = str(err_data.get("name") or err_obj.get("name") or "")
        message = str(err_data.get("message") or err_obj.get("message") or "")
        if "AccessDenied" in exc_name:
            return {
                "category": "authentication_error",
                "code": "odoo_access_denied",
                "message": message or "Odoo rejected user login or API key (AccessDenied).",
            }
        if "AccessError" in exc_name:
            return {
                "category": "authorization_error",
                "code": "odoo_access_error",
                "message": message or "Odoo user lacks access rights for this model/operation (AccessError).",
            }
        if "ValidationError" in exc_name or "UserError" in exc_name:
            return {
                "category": "validation_error",
                "code": "odoo_validation_error",
                "message": message,
            }
        return {"message": message} if message else {}


# ============================================================================
# 5. ERPNext VMS Provider Adapter (Stage 2 Readiness & Contract Definition)
# ============================================================================


class ErpNextVmsAdapter(ProviderAdapter):
    """Formal adapter contract and Stage 3B read-only VMS implementation for ERPNext."""

    DEFAULT_DOCTYPE_FIELDS: dict[str, list[str]] = {
        "Supplier": [
            "name",
            "supplier_name",
            "supplier_group",
            "supplier_type",
            "country",
            "default_currency",
            "disabled",
            "modified",
        ],
        "Item": [
            "name",
            "item_code",
            "item_name",
            "item_group",
            "stock_uom",
            "is_stock_item",
            "is_purchase_item",
            "disabled",
            "modified",
        ],
        "Purchase Order": [
            "name",
            "supplier",
            "transaction_date",
            "schedule_date",
            "status",
            "company",
            "currency",
            "grand_total",
            "per_received",
            "docstatus",
            "modified",
        ],
        "Purchase Receipt": [
            "name",
            "supplier",
            "posting_date",
            "status",
            "company",
            "currency",
            "grand_total",
            "docstatus",
            "modified",
        ],
    }

    def provider_metadata(self) -> ProviderAdapterMetadata:
        return ProviderAdapterMetadata(
            adapter_key="erpnext-vms",
            provider_name="ERPNext / Frappe",
            product_name="ERPNext Vendor Management & Buying Module",
            system_category=SystemCategory.VMS,
            supported_versions=["v14", "v15"],
            adapter_version="1.0.0",
            is_test_provider=False,
            implementation_stage=AdapterImplementationStage.IMPLEMENTED,
            description=(
                "ERPNext VMS adapter using Frappe token authentication (Authorization: token api_key:api_secret) "
                "for read-only Suppliers, Items, Purchase Orders, and Purchase Receipts with offset pagination."
            ),
            supported_auth_methods=["api_key"],
            required_config_fields=[],
            optional_config_fields=[
                ConfigFieldRequirement(
                    name="company",
                    field_type="string",
                    required=False,
                    description="Default ERPNext Company name for Purchase Orders and Receipts.",
                ),
                ConfigFieldRequirement(
                    name="default_warehouse",
                    field_type="string",
                    required=False,
                    description="Default ERPNext Warehouse name for Purchase Order line items.",
                ),
            ],
            required_credential_fields_by_auth={
                "api_key": ["api_key", "password"],  # api_key + api_secret (stored in password or client_secret)
            },
            required_scopes_or_permissions=[
                "DocType: Supplier (read)",
                "DocType: Item (read)",
                "DocType: Purchase Order (read)",
                "DocType: Purchase Receipt (read)",
            ],
            resources=[
                ProviderResourceSpec(
                    name="vendors",
                    canonical_entity_type="vendor",
                    endpoint_path="/api/resource/Supplier",
                    read_operations=["read", "list"],
                    write_operations=[],
                    required_permissions=["Supplier:read"],
                    notes="Maps to ERPNext DocType 'Supplier'. Stage 3B enables read & list only.",
                ),
                ProviderResourceSpec(
                    name="products",
                    canonical_entity_type="product",
                    endpoint_path="/api/resource/Item",
                    read_operations=["read", "list"],
                    write_operations=[],
                    required_permissions=["Item:read"],
                    notes="Maps to ERPNext DocType 'Item'. Stage 3B enables read & list only.",
                ),
                ProviderResourceSpec(
                    name="purchase_orders",
                    canonical_entity_type="purchase_order_reference",
                    endpoint_path="/api/resource/Purchase%20Order",
                    read_operations=["read", "list"],
                    write_operations=[],
                    required_permissions=["Purchase Order:read"],
                    notes="Maps to ERPNext DocType 'Purchase Order'. Stage 3B enables read & list only.",
                ),
                ProviderResourceSpec(
                    name="goods_receipts",
                    canonical_entity_type="goods_receipt",
                    endpoint_path="/api/resource/Purchase%20Receipt",
                    read_operations=["read", "list"],
                    write_operations=[],
                    required_permissions=["Purchase Receipt:read"],
                    notes="Maps to ERPNext DocType 'Purchase Receipt'. Stage 3B enables read & list only.",
                ),
            ],
            pagination_strategies=["offset"],
            default_pagination_rules={
                "strategy": "offset",
                "page_size_param": "limit_page_length",
                "default_page_size": 50,
                "max_page_size": 500,
                "offset_param": "limit_start",
                "items_path": "data",
                "max_pages": 50,
            },
            supports_webhooks=True,
            webhook_signature_header="X-Frappe-Webhook-Signature",
            supports_polling=True,
            supports_token_refresh=False,
            supports_remote_revocation=False,
            health_probe_path="/api/method/frappe.auth.get_logged_user",
            known_restrictions=[
                "ERPNext authentication requires both API Key and API Secret formatted as 'Authorization: token <api_key>:<api_secret>'.",
                "Stage 3B enables read & list operations only; create, update, submit, and delete operations remain disabled.",
            ],
            env_var_names=["ERPNEXT_API_KEY", "ERPNEXT_SECRET_KEY", "ERPNEXT_URL"],
        )

    def build_default_definition_payload(self, base_url: str) -> dict[str, Any]:
        """Generate a read-only ERPNext VMS IntegrationDefinition covering Supplier, Item, PO, and PR."""
        meta = self.provider_metadata()
        mappings = [
            ("vendors", "vendor", "Supplier", "/api/resource/Supplier"),
            ("products", "product", "Item", "/api/resource/Item"),
            ("purchase_orders", "purchase_order", "Purchase Order", "/api/resource/Purchase%20Order"),
            ("goods_receipts", "goods_receipt", "Purchase Receipt", "/api/resource/Purchase%20Receipt"),
        ]
        resources: list[dict[str, Any]] = []
        for plural, singular, doctype, path in mappings:
            fields_json = json.dumps(self.DEFAULT_DOCTYPE_FIELDS[doctype])
            resources.append(
                {
                    "name": f"list_{plural}",
                    "method": "GET",
                    "path": path,
                    "default_query_params": {"fields": fields_json},
                    "query_params": ["limit_page_length", "limit_start", "fields", "filters", "order_by"],
                }
            )
            resources.append(
                {
                    "name": f"get_{singular}",
                    "method": "GET",
                    "path": f"{path}/{{record_id}}",
                    "default_query_params": {"fields": fields_json},
                    "query_params": ["fields"],
                }
            )

        return {
            "base_url": base_url,
            "default_headers": {"Accept": "application/json"},
            "default_query_params": {},
            "auth_reference": {"adapter_key": meta.adapter_key},
            "resources": resources,
            "pagination_rules": dict(meta.default_pagination_rules),
            "timeout_settings": {"connect_seconds": 5.0, "read_seconds": 20.0, "write_seconds": 20.0},
            "rate_limit_settings": {"requests_per_minute": 120},
            "error_mappings": {
                "401": "authentication_error",
                "403": "authorization_error",
                "404": "upstream_not_found",
                "429": "rate_limited",
            },
            "max_response_bytes": 2_097_152,
        }

    def _validate_provider_specific_credentials(
        self,
        *,
        auth_method: str,
        credential_payload: dict[str, Any],
        extra_config: dict[str, Any],
    ) -> tuple[list[str], list[str]]:
        errors: list[str] = []
        api_key = credential_payload.get("api_key")
        api_secret = (
            credential_payload.get("api_secret")
            or credential_payload.get("password")
            or credential_payload.get("client_secret")
        )
        if not api_key or not str(api_key).strip():
            errors.append("ERPNext requires 'api_key'.")
        if not api_secret or not str(api_secret).strip():
            errors.append(
                "ERPNext requires both API Key and API Secret (provide 'api_secret' or 'password')."
            )
        return errors, []

    def validate_credentials(
        self,
        *,
        auth_method: str,
        credential_payload: dict[str, Any],
        extra_config: dict[str, Any] | None = None,
    ) -> CredentialValidationResult:
        meta = self.provider_metadata()
        errors: list[str] = []
        if auth_method not in meta.supported_auth_methods:
            errors.append(
                f"Authentication method '{auth_method}' is not supported by '{meta.adapter_key}'."
            )
        p_errors, p_warnings = self._validate_provider_specific_credentials(
            auth_method=auth_method,
            credential_payload=credential_payload,
            extra_config=extra_config or {},
        )
        errors.extend(p_errors)
        return CredentialValidationResult(
            valid=len(errors) == 0,
            adapter_key=meta.adapter_key,
            auth_method=auth_method,
            errors=errors,
            warnings=p_warnings,
            redacted_summary={
                "provided_fields": sorted(
                    k for k, v in credential_payload.items() if v is not None and v != ""
                ),
                "redacted_preview": redact_data(credential_payload),
            },
        )

    def build_auth_headers_and_query(
        self,
        *,
        auth_method: str,
        secrets_dict: dict[str, Any],
        metadata_safe: dict[str, Any],
        extra_config: dict[str, Any] | None = None,
    ) -> tuple[dict[str, str], dict[str, str]]:
        api_key = secrets_dict.get("api_key")
        api_secret = (
            secrets_dict.get("api_secret")
            or secrets_dict.get("password")
            or secrets_dict.get("client_secret")
        )
        if not api_key:
            raise RCHError(
                status_code=401,
                error_category="authentication_error",
                code="erpnext_missing_api_key",
                message="ERPNext credentials missing api_key.",
            )
        # Support either combined 'key:secret' in api_key or separate api_key + api_secret
        if ":" in str(api_key) and not api_secret:
            token_pair = str(api_key)
        elif api_secret:
            token_pair = f"{api_key}:{api_secret}"
        else:
            raise RCHError(
                status_code=401,
                error_category="authentication_error",
                code="erpnext_missing_api_secret",
                message="ERPNext authentication requires both api_key and api_secret.",
            )
        return {"Authorization": f"token {token_pair}"}, {}

    def _parse_provider_error_payload(
        self,
        *,
        status_code: int,
        body_text: str,
        headers: dict[str, str],
    ) -> dict[str, Any]:
        if not body_text:
            return {}
        try:
            data = json.loads(body_text)
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        exc_type = str(data.get("exc_type") or "")
        msg = str(data.get("message") or data.get("_error_message") or "")
        cat_map = {
            "AuthenticationError": "authentication_error",
            "PermissionError": "authorization_error",
            "ValidationError": "validation_error",
            "MandatoryError": "validation_error",
            "DuplicateEntryError": "conflict_error",
            "DoesNotExistError": "upstream_not_found",
            "LinkValidationError": "validation_error",
        }
        return {
            "category": cat_map.get(exc_type),
            "code": f"erpnext_{exc_type.lower()}" if exc_type else None,
            "message": msg,
        }


# ============================================================================
# Provider Adapter Registry & Safe Local Environment Readiness Inspector
# ============================================================================


_ADAPTER_REGISTRY: dict[str, ProviderAdapter] = {}


def register_provider_adapter(adapter: ProviderAdapter) -> None:
    key = adapter.adapter_key()
    _ADAPTER_REGISTRY[key] = adapter


def _init_default_adapters() -> None:
    for adapter in (
        GenericRestProviderAdapter(),
        GenericGraphQLProviderAdapter(),
        GenericSoapProviderAdapter(),
        LocalTestProviderAdapter(),
        HubSpotCrmAdapter(),
        OdooImsAdapter(),
        ErpNextVmsAdapter(),
    ):
        register_provider_adapter(adapter)


_init_default_adapters()


def list_provider_adapters() -> list[ProviderAdapter]:
    return list(_ADAPTER_REGISTRY.values())


def get_provider_adapter(adapter_key: str) -> ProviderAdapter | None:
    return _ADAPTER_REGISTRY.get(adapter_key)


def resolve_adapter_for_connector_key(connector_key: str) -> ProviderAdapter:
    """Resolve a registered ProviderAdapter by connector_key, falling back to GenericRestProviderAdapter."""
    adapter = _ADAPTER_REGISTRY.get(connector_key)
    if adapter is not None:
        return adapter
    return _ADAPTER_REGISTRY["generic-rest"]


def inspect_env_variable_presence(
    var_names: list[str],
    *,
    env_local_path: pathlib.Path | None = None,
) -> dict[str, dict[str, bool]]:
    """Check whether variable names exist in process env or `.env.local` WITHOUT reading or returning values."""
    if env_local_path is None:
        # Resolve repo root `.env.local` safely
        candidates = [
            pathlib.Path.cwd() / ".env.local",
            pathlib.Path.cwd().parent / ".env.local",
            pathlib.Path(__file__).resolve().parents[4] / ".env.local",
        ]
        for c in candidates:
            if c.is_file():
                env_local_path = c
                break

    file_keys_present: dict[str, bool] = {}
    if env_local_path and env_local_path.is_file():
        for raw_line in env_local_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k_clean = k.strip()
            v_clean = v.strip().strip("\"'")
            file_keys_present[k_clean] = len(v_clean) > 0

    report: dict[str, dict[str, bool]] = {}
    for name in var_names:
        in_process = bool(os.environ.get(name, "").strip())
        in_file = bool(file_keys_present.get(name, False))
        report[name] = {
            "present_in_process_env": in_process,
            "present_in_env_local_file": in_file,
            "present_anywhere": in_process or in_file,
        }
    return report


def evaluate_provider_readiness(
    adapter_key: str,
    *,
    env_local_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Return a non-secret readiness report for a registered provider adapter."""
    adapter = get_provider_adapter(adapter_key)
    if adapter is None:
        raise RCHError(
            status_code=404,
            error_category="not_found",
            code="provider_adapter_not_found",
            message=f"Provider adapter '{adapter_key}' is not registered.",
        )

    meta = adapter.provider_metadata()
    env_presence = inspect_env_variable_presence(meta.env_var_names, env_local_path=env_local_path)
    missing_env_vars = [
        k for k, info in env_presence.items() if not info["present_anywhere"]
    ]
    present_env_vars = [
        k for k, info in env_presence.items() if info["present_anywhere"]
    ]

    blockers: list[str] = []
    if meta.implementation_stage == AdapterImplementationStage.READINESS_DEFINED_STAGE3:
        blockers.append(
            f"Adapter '{meta.adapter_key}' is in Stage 2 ('{meta.implementation_stage.value}'); "
            "live Stage 3 provider operations are not yet enabled."
        )
    if missing_env_vars:
        blockers.append(
            f"Missing environment/connection parameters for local bootstrap: {missing_env_vars}."
        )
    for req_cfg in meta.required_config_fields:
        blockers.append(
            f"Connection configuration must supply '{req_cfg.name}' ({req_cfg.description})."
        )

    return {
        "adapter_key": meta.adapter_key,
        "provider_name": meta.provider_name,
        "product_name": meta.product_name,
        "system_category": meta.system_category.value,
        "implementation_stage": meta.implementation_stage.value,
        "is_test_provider": meta.is_test_provider,
        "supported_auth_methods": meta.supported_auth_methods,
        "required_config_fields": [
            {
                "name": f.name,
                "field_type": f.field_type,
                "required": f.required,
                "description": f.description,
                "allowed_values": f.allowed_values,
            }
            for f in meta.required_config_fields
        ],
        "required_scopes_or_permissions": meta.required_scopes_or_permissions,
        "health_probe_path": meta.health_probe_path,
        "env_variable_presence": env_presence,
        "present_env_variables": present_env_vars,
        "missing_env_variables": missing_env_vars,
        "known_restrictions": meta.known_restrictions,
        "remaining_blockers": blockers,
        "ready_for_live_connectivity": (
            meta.implementation_stage == AdapterImplementationStage.IMPLEMENTED
            and len(missing_env_vars) == 0
        ),
    }
