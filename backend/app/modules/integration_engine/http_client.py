from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import urljoin

import httpx
import jsonschema

from app.core.errors import RCHError
from app.core.messaging import get_redis_client
from app.core.redaction import redact_data
from app.core.telemetry import get_correlation_id
from app.modules.integration_engine.adapters import ProviderAdapter
from app.modules.integration_engine.ssrf import validate_outbound_url

MAX_REQUEST_BODY_BYTES = 2_097_152  # 2 MiB


def _extract_by_dot_path(data: Any, path: str) -> Any:
    if not path:
        return data
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def _enforce_local_rate_limit(connection_id: str, rpm: int) -> None:
    """Sliding 60-second counter in Redis per connection (best-effort if Redis unavailable)."""
    if rpm <= 0:
        return
    try:
        client = get_redis_client()
        bucket = int(time.time() // 60)
        key = f"rch:ratelimit:{connection_id}:{bucket}"
        count = client.incr(key)
        if count == 1:
            client.expire(key, 65)
        if count > rpm:
            raise RCHError(
                status_code=429,
                error_category="rate_limited",
                code="local_rate_limit_exceeded",
                message=f"Outbound request rate limit ({rpm} req/min) exceeded for connection.",
                remediation="Wait for the current rate-limit window to reset or increase connection RPM.",
            )
    except RCHError:
        raise
    except Exception:
        # Do not silently hide rate limits in normal operation, but avoid crashing if Redis is unreachable in unit tests
        return


def _classify_http_error(
    status_code: int,
    body_preview: str,
    headers: dict[str, str],
    error_mappings: dict[str, str],
) -> RCHError:
    mapped_category = error_mappings.get(str(status_code))
    if status_code in (401, 403):
        return RCHError(
            status_code=502,
            error_category=mapped_category or "authentication_error",
            code=f"upstream_http_{status_code}",
            message=f"External provider rejected credentials (HTTP {status_code}).",
            remediation="Verify connection credentials, token expiry, and required scopes.",
            details={"upstream_status": status_code, "upstream_body": body_preview},
        )
    if status_code == 429:
        retry_after = headers.get("retry-after") or headers.get("Retry-After")
        return RCHError(
            status_code=429,
            error_category=mapped_category or "rate_limited",
            code="upstream_rate_limited",
            message="External provider rate-limited this request (HTTP 429).",
            remediation="Retry after the provider Retry-After window.",
            details={
                "upstream_status": 429,
                "retry_after": retry_after,
                "upstream_body": body_preview,
            },
        )
    if 400 <= status_code < 500:
        return RCHError(
            status_code=502,
            error_category=mapped_category or "upstream_client_error",
            code=f"upstream_http_{status_code}",
            message=f"External provider returned client error HTTP {status_code}.",
            remediation="Verify request parameters, resource path, and payload schema.",
            details={"upstream_status": status_code, "upstream_body": body_preview},
        )
    return RCHError(
        status_code=502,
        error_category=mapped_category or "upstream_server_error",
        code=f"upstream_http_{status_code}",
        message=f"External provider returned server error HTTP {status_code}.",
        remediation="Retry with backoff; if a write operation occurred, reconcile before retrying.",
        details={"upstream_status": status_code, "upstream_body": body_preview},
    )


def _send_single_request(
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    query_params: dict[str, Any],
    json_body: dict[str, Any] | None,
    timeout_settings: dict[str, Any],
    max_response_bytes: int,
    allow_test_provider_host: bool,
    error_mappings: dict[str, str],
    response_schema: dict[str, Any] | None,
    adapter: ProviderAdapter | None = None,
) -> tuple[int, Any, dict[str, str]]:
    validated_url = validate_outbound_url(
        url,
        allow_test_provider_host=allow_test_provider_host,
        resolve_dns=True,
    )

    body_bytes: bytes | None = None
    if json_body is not None:
        body_bytes = json.dumps(json_body).encode("utf-8")
        if len(body_bytes) > MAX_REQUEST_BODY_BYTES:
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="request_body_too_large",
                message=f"Outbound request body exceeds {MAX_REQUEST_BODY_BYTES} bytes.",
            )

    timeout = httpx.Timeout(
        connect=float(timeout_settings.get("connect_seconds", 5.0)),
        read=float(timeout_settings.get("read_seconds", 15.0)),
        write=float(timeout_settings.get("write_seconds", 15.0)),
        pool=5.0,
    )

    req_headers = dict(headers)
    req_headers.setdefault("X-Correlation-ID", get_correlation_id())
    if body_bytes is not None:
        req_headers.setdefault("Content-Type", "application/json")

    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            with client.stream(
                method=method,
                url=validated_url,
                headers=req_headers,
                params=query_params,
                content=body_bytes,
            ) as resp:
                if 300 <= resp.status_code < 400:
                    raise RCHError(
                        status_code=502,
                        error_category="redirect_blocked",
                        code="outbound_redirect_blocked",
                        message=f"Outbound HTTP redirect ({resp.status_code}) was blocked for SSRF protection.",
                        remediation="Configure the canonical direct endpoint URL without redirects.",
                        details={"upstream_status": resp.status_code},
                    )

                chunks: list[bytes] = []
                total_bytes = 0
                for chunk in resp.iter_bytes():
                    total_bytes += len(chunk)
                    if total_bytes > max_response_bytes:
                        raise RCHError(
                            status_code=502,
                            error_category="response_too_large",
                            code="upstream_response_too_large",
                            message=f"External response exceeded configured limit of {max_response_bytes} bytes.",
                        )
                    chunks.append(chunk)

                raw_body = b"".join(chunks)
                resp_headers = {k: v for k, v in resp.headers.items()}
                status_code = resp.status_code
    except RCHError:
        raise
    except httpx.TimeoutException as exc:
        raise RCHError(
            status_code=504,
            error_category="timeout",
            code="upstream_timeout",
            message=f"External provider request timed out: {exc}",
            remediation="Inspect upstream latency or adjust connection timeout settings; reconcile before retrying writes.",
        ) from exc
    except httpx.HTTPError as exc:
        raise RCHError(
            status_code=502,
            error_category="network_error",
            code="upstream_network_error",
            message=f"Network error contacting external provider: {exc}",
            remediation="Verify upstream endpoint availability and network connectivity.",
        ) from exc

    text_body = raw_body.decode("utf-8", errors="replace")
    if status_code >= 400:
        if adapter is not None:
            raise adapter.normalize_error(
                status_code=status_code,
                body_text=text_body[:500],
                headers=resp_headers,
                error_mappings=error_mappings,
            )
        raise _classify_http_error(status_code, text_body[:500], resp_headers, error_mappings)

    if not text_body.strip():
        parsed_data: Any = None
    else:
        try:
            parsed_data = json.loads(text_body)
        except json.JSONDecodeError as exc:
            raise RCHError(
                status_code=502,
                error_category="malformed_response",
                code="upstream_invalid_json",
                message=f"External provider returned malformed JSON: {exc.msg}",
                remediation="Inspect upstream payload format and connector response expectations.",
                details={"preview": text_body[:300]},
            ) from exc

    if response_schema:
        try:
            jsonschema.validate(instance=parsed_data, schema=response_schema)
        except jsonschema.ValidationError as exc:
            raise RCHError(
                status_code=502,
                error_category="malformed_response",
                code="upstream_schema_mismatch",
                message=f"External response failed configured JSON schema validation: {exc.message}",
                remediation="Review connector response schema or external API version.",
            ) from exc

    return status_code, parsed_data, redact_data(resp_headers)


def execute_outbound_operation(
    *,
    connection_id: str,
    base_url: str,
    resource: dict[str, Any],
    default_headers: dict[str, str],
    default_query_params: dict[str, str],
    auth_headers: dict[str, str] | None,
    auth_query_params: dict[str, str] | None,
    path_params: dict[str, str],
    query_params: dict[str, Any],
    extra_headers: dict[str, str],
    json_body: dict[str, Any] | None,
    pagination_rules: dict[str, Any],
    timeout_settings: dict[str, Any],
    rate_limit_settings: dict[str, Any],
    error_mappings: dict[str, str],
    max_response_bytes: int,
    allow_test_provider_host: bool,
    paginate: bool = False,
    max_pages_override: int | None = None,
    idempotency_key: str | None = None,
    adapter: ProviderAdapter | None = None,
    extra_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute an HTTP operation (single or paginated) with full security and schema validation."""
    rpm = int(rate_limit_settings.get("requests_per_minute", 60))
    if adapter is not None and adapter.adapter_key() == "odoo-ims":
        _enforce_local_rate_limit(connection_id, rpm)
        return adapter.execute_jsonrpc_operation(  # type: ignore[attr-defined]
            base_url=base_url,
            resource=resource,
            auth_headers=auth_headers or {},
            extra_config=extra_config,
            path_params=path_params,
            query_params=query_params,
            pagination_rules=pagination_rules,
            timeout_settings=timeout_settings,
            max_response_bytes=max_response_bytes,
            allow_test_provider_host=allow_test_provider_host,
            paginate=paginate,
            max_pages_override=max_pages_override,
        )
    if adapter is not None and (
        adapter.adapter_key() == "generic-graphql" or resource.get("protocol") == "graphql"
    ):
        _enforce_local_rate_limit(connection_id, rpm)
        gql_adapter = adapter
        if not hasattr(gql_adapter, "execute_graphql_operation"):
            from app.modules.integration_engine.adapters import resolve_adapter_for_connector_key

            gql_adapter = resolve_adapter_for_connector_key("generic-graphql")
        res = gql_adapter.execute_graphql_operation(  # type: ignore[attr-defined]
            base_url=base_url,
            resource=resource,
            default_headers=default_headers,
            auth_headers=auth_headers or {},
            auth_query_params=auth_query_params,
            extra_config=extra_config,
            query_params=query_params,
            extra_headers=extra_headers,
            json_body=json_body,
            pagination_rules=pagination_rules,
            timeout_settings=timeout_settings,
            max_response_bytes=max_response_bytes,
            allow_test_provider_host=allow_test_provider_host,
            error_mappings=error_mappings,
            paginate=paginate,
            max_pages_override=max_pages_override,
        )
        res["correlation_id"] = get_correlation_id()
        return res
    if adapter is not None and (
        adapter.adapter_key() == "generic-soap" or resource.get("protocol") == "soap"
    ):
        _enforce_local_rate_limit(connection_id, rpm)
        soap_adapter = adapter
        if not hasattr(soap_adapter, "execute_soap_operation"):
            from app.modules.integration_engine.adapters import resolve_adapter_for_connector_key

            soap_adapter = resolve_adapter_for_connector_key("generic-soap")
        res = soap_adapter.execute_soap_operation(  # type: ignore[attr-defined]
            base_url=base_url,
            resource=resource,
            default_headers=default_headers,
            auth_headers=auth_headers or {},
            auth_query_params=auth_query_params,
            extra_config=extra_config,
            query_params=query_params,
            extra_headers=extra_headers,
            json_body=json_body,
            timeout_settings=timeout_settings,
            max_response_bytes=max_response_bytes,
            allow_test_provider_host=allow_test_provider_host,
            error_mappings=error_mappings,
        )
        res["correlation_id"] = get_correlation_id()
        return res
    method = str(resource["method"]).upper()
    raw_path = str(resource["path"])
    try:
        resolved_path = raw_path.format(**path_params)
    except KeyError as exc:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="missing_path_param",
            message=f"Missing required path parameter: {exc}",
        ) from exc

    req_schema = resource.get("request_schema") or {}
    if json_body is not None and req_schema:
        try:
            jsonschema.validate(instance=json_body, schema=req_schema)
        except jsonschema.ValidationError as exc:
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="request_schema_mismatch",
                message=f"Request body failed configured JSON schema validation: {exc.message}",
            ) from exc

    full_url = urljoin(base_url.rstrip("/") + "/", resolved_path.lstrip("/"))
    merged_headers: dict[str, str] = {}
    merged_headers.update(default_headers)
    merged_headers.update(resource.get("headers") or {})
    if auth_headers:
        merged_headers.update(auth_headers)
    merged_headers.update(extra_headers)
    if idempotency_key:
        merged_headers["Idempotency-Key"] = idempotency_key

    base_query: dict[str, Any] = {}
    base_query.update(default_query_params)
    base_query.update(resource.get("default_query_params") or {})
    if auth_query_params:
        base_query.update(auth_query_params)
    base_query.update(query_params)

    rpm = int(rate_limit_settings.get("requests_per_minute", 60))
    resp_schema = resource.get("response_schema") or None

    effective_pagination = dict(pagination_rules)
    if resource.get("pagination_override"):
        effective_pagination.update(resource["pagination_override"])

    strategy = str(effective_pagination.get("strategy", "none"))
    if not paginate or strategy == "none" or method != "GET":
        _enforce_local_rate_limit(connection_id, rpm)
        status_code, data, resp_headers = _send_single_request(
            method=method,
            url=full_url,
            headers=merged_headers,
            query_params=base_query,
            json_body=json_body,
            timeout_settings=timeout_settings,
            max_response_bytes=max_response_bytes,
            allow_test_provider_host=allow_test_provider_host,
            error_mappings=error_mappings,
            response_schema=resp_schema,
            adapter=adapter,
        )
        items_path = effective_pagination.get("items_path", "items")
        extracted_items = _extract_by_dot_path(data, items_path) if isinstance(data, dict) else None
        return {
            "status_code": status_code,
            "pages_fetched": 1,
            "items": extracted_items if isinstance(extracted_items, list) else None,
            "data": data,
            "headers_redacted": resp_headers,
            "correlation_id": get_correlation_id(),
        }

    # Paginated GET loop with cursor / offset / link_header + loop detection
    max_pages = max_pages_override or int(effective_pagination.get("max_pages", 20))
    page_size_param = str(effective_pagination.get("page_size_param", "limit"))
    default_page_size = int(effective_pagination.get("default_page_size", 50))
    cursor_param = str(effective_pagination.get("cursor_param", "cursor"))
    cursor_response_path = str(effective_pagination.get("cursor_response_path", "next_cursor"))
    offset_param = str(effective_pagination.get("offset_param", "offset"))
    items_path = str(effective_pagination.get("items_path", "items"))

    all_items: list[Any] = []
    seen_cursors: set[str] = set()
    current_query = dict(base_query)
    current_query.setdefault(page_size_param, default_page_size)
    current_url = full_url
    pages_fetched = 0
    last_status = 200
    last_headers: dict[str, str] = {}
    last_data: Any = None
    offset = int(current_query.get(offset_param, 0)) if strategy == "offset" else 0

    while pages_fetched < max_pages:
        _enforce_local_rate_limit(connection_id, rpm)
        if strategy == "offset":
            current_query[offset_param] = offset
        last_status, last_data, last_headers = _send_single_request(
            method="GET",
            url=current_url,
            headers=merged_headers,
            query_params=current_query,
            json_body=None,
            timeout_settings=timeout_settings,
            max_response_bytes=max_response_bytes,
            allow_test_provider_host=allow_test_provider_host,
            error_mappings=error_mappings,
            response_schema=resp_schema,
            adapter=adapter,
        )
        pages_fetched += 1
        page_items = (
            _extract_by_dot_path(last_data, items_path)
            if isinstance(last_data, dict)
            else (last_data if isinstance(last_data, list) else [])
        )
        if not isinstance(page_items, list):
            break
        all_items.extend(page_items)

        if strategy == "cursor":
            next_cursor = (
                _extract_by_dot_path(last_data, cursor_response_path)
                if isinstance(last_data, dict)
                else None
            )
            if not next_cursor or str(next_cursor) in seen_cursors:
                break
            seen_cursors.add(str(next_cursor))
            current_query[cursor_param] = str(next_cursor)
        elif strategy == "offset":
            page_size = int(current_query.get(page_size_param, default_page_size))
            if len(page_items) < page_size:
                break
            offset += len(page_items)
        elif strategy == "link_header":
            link_header = last_headers.get("link") or last_headers.get("Link") or ""
            next_url = None
            for part in link_header.split(","):
                if 'rel="next"' in part:
                    start = part.find("<")
                    end = part.find(">")
                    if start != -1 and end != -1:
                        next_url = part[start + 1 : end]
                        break
            if not next_url or next_url in seen_cursors:
                break
            seen_cursors.add(next_url)
            current_url = next_url
            current_query = {}
        else:
            break

    return {
        "status_code": last_status,
        "pages_fetched": pages_fetched,
        "items": all_items,
        "data": last_data,
        "headers_redacted": last_headers,
        "correlation_id": get_correlation_id(),
    }
