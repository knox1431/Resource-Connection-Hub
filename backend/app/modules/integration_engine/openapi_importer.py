from __future__ import annotations

import hashlib
import json
from typing import Any

import yaml

from app.core.errors import RCHError

MAX_OPENAPI_SPEC_BYTES = 1_048_576  # 1 MiB safety limit
ALLOWED_HTTP_METHODS = {"get", "post", "put", "patch", "delete"}


def _check_external_refs(obj: Any, *, depth: int = 0) -> None:
    if depth > 30:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="openapi_excessive_nesting",
            message="OpenAPI specification exceeds safe nesting depth.",
        )
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "$ref" and isinstance(v, str):
                if not v.startswith("#/"):
                    raise RCHError(
                        status_code=400,
                        error_category="ssrf_blocked",
                        code="openapi_external_ref_blocked",
                        message=f"External OpenAPI $ref '{v}' is prohibited for security reasons.",
                        remediation="Bundle or inline all schemas using local '#/components/...' references.",
                    )
            else:
                _check_external_refs(v, depth=depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            _check_external_refs(item, depth=depth + 1)


def _resolve_local_ref(spec: dict[str, Any], schema: Any) -> dict[str, Any]:
    if not isinstance(schema, dict):
        return {}
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        parts = ref[2:].split("/")
        cur: Any = spec
        for p in parts:
            if isinstance(cur, dict) and p in cur:
                cur = cur[p]
            else:
                return {}
        return cur if isinstance(cur, dict) else {}
    return schema


def parse_and_validate_openapi(raw_spec: str) -> dict[str, Any]:
    """Safely parse an OpenAPI 3.x YAML/JSON spec into a structured integration definition payload."""
    encoded = raw_spec.encode("utf-8")
    if len(encoded) > MAX_OPENAPI_SPEC_BYTES:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="openapi_too_large",
            message=f"OpenAPI specification exceeds {MAX_OPENAPI_SPEC_BYTES} bytes.",
        )

    try:
        parsed = yaml.safe_load(raw_spec)
    except Exception as exc:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="openapi_parse_error",
            message=f"Failed to parse OpenAPI YAML/JSON: {exc}",
        ) from exc

    if not isinstance(parsed, dict):
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="openapi_invalid_root",
            message="OpenAPI specification must be a JSON/YAML object.",
        )

    version = str(parsed.get("openapi", ""))
    if not version.startswith("3."):
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="openapi_version_unsupported",
            message="Only OpenAPI 3.x specifications are supported.",
        )

    _check_external_refs(parsed)

    servers = parsed.get("servers") or []
    base_url = ""
    if isinstance(servers, list) and servers and isinstance(servers[0], dict):
        base_url = str(servers[0].get("url", "")).strip()

    paths = parsed.get("paths")
    if not isinstance(paths, dict) or not paths:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="openapi_no_paths",
            message="OpenAPI specification must declare at least one path.",
        )

    resources: list[dict[str, Any]] = []
    for path_str, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        for method, operation in path_item.items():
            method_lower = method.lower()
            if method_lower not in ALLOWED_HTTP_METHODS or not isinstance(operation, dict):
                continue

            clean_name = (
                operation.get("operationId")
                or f"{method_lower}_{path_str.strip('/').replace('/', '_').replace('{', '').replace('}', '')}"
            )
            query_params: list[str] = []
            for param in operation.get("parameters") or []:
                if isinstance(param, dict) and param.get("in") == "query" and param.get("name"):
                    query_params.append(str(param["name"]))

            request_schema: dict[str, Any] = {}
            req_body = operation.get("requestBody")
            if isinstance(req_body, dict):
                content = req_body.get("content") or {}
                app_json = content.get("application/json") or {}
                request_schema = _resolve_local_ref(parsed, app_json.get("schema"))

            response_schema: dict[str, Any] = {}
            responses = operation.get("responses") or {}
            for ok_code in ("200", "201", "202"):
                if ok_code in responses and isinstance(responses[ok_code], dict):
                    content = responses[ok_code].get("content") or {}
                    app_json = content.get("application/json") or {}
                    response_schema = _resolve_local_ref(parsed, app_json.get("schema"))
                    break

            resources.append(
                {
                    "name": str(clean_name)[:120],
                    "method": method_lower.upper(),
                    "path": str(path_str),
                    "query_params": query_params,
                    "request_schema": request_schema,
                    "response_schema": response_schema,
                    "pagination_override": None,
                }
            )

    if not resources:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="openapi_no_operations",
            message="No supported HTTP operations (GET/POST/PUT/PATCH/DELETE) were found in OpenAPI spec.",
        )

    checksum = hashlib.sha256(
        json.dumps(parsed, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    return {
        "base_url": base_url,
        "resources": resources,
        "checksum": checksum,
    }
