"""Generic Local Test Provider (Non-Production Test Harness).

This service is strictly a local test provider used to validate the RCH
connector framework, authentication lifecycle, pagination, rate limiting,
timeouts, malformed responses, metadata discovery, webhooks, and reliable
external write reconciliation. It is NEVER a real external integration.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
import uuid
from typing import Any

import httpx
from fastapi import FastAPI, Form, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

app = FastAPI(
    title="RCH Generic Local Test Provider (Test Harness Only)",
    version="1.0.0-test",
    description=(
        "Non-production local test provider for validating RCH connector, "
        "integration engine, auth, discovery, sync, and workflow behaviors."
    ),
)

TEST_PROVIDER_BANNER = "LOCAL_TEST_PROVIDER_NON_PRODUCTION"


class TestProviderState:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.api_keys: set[str] = {"test-api-key-valid"}
        self.static_bearer_tokens: set[str] = {"test-bearer-valid"}
        self.basic_users: dict[str, str] = {"testuser": "testpass"}
        self.oauth_clients: dict[str, dict[str, Any]] = {
            "test-client-id": {
                "client_secret": "test-client-secret",
                "scopes": {"read:all", "write:all", "read:orders", "write:inventory", "write:procurement"},
            }
        }
        self.auth_codes: dict[str, dict[str, Any]] = {}
        self.access_tokens: dict[str, dict[str, Any]] = {}
        self.refresh_tokens: dict[str, dict[str, Any]] = {}
        self.token_ttl_seconds: int = 300
        self.rotate_refresh_tokens: bool = True
        self.metadata_discovery_enabled: bool = True
        self.webhook_secret: str = "test-webhook-signing-secret"

        # Fault injection counters/settings
        self.delay_ms: int = 0
        self.rate_limit_remaining: int = 0
        self.retry_after_seconds: int = 1
        self.malformed_remaining: int = 0
        self.fail_write_mode: str | None = None  # None | reject_before_write | fail_after_write_uncertain
        self.fail_write_remaining: int = 0

        # Idempotency & resource store
        self.idempotency_cache: dict[str, dict[str, Any]] = {}
        self.write_operations: list[dict[str, Any]] = []
        self.resources: dict[str, list[dict[str, Any]]] = {
            "customers": [
                {
                    "ext_id": "CUST-001",
                    "company_name": "Acme Industrial Supply",
                    "contact_email": "ops@acme-test.example",
                    "currency_code": "USD",
                    "status": "active",
                    "updated_at": "2026-11-28T00:00:00Z",
                },
                {
                    "ext_id": "CUST-002",
                    "company_name": "Northstar Manufacturing",
                    "contact_email": "buyer@northstar-test.example",
                    "currency_code": "USD",
                    "status": "active",
                    "updated_at": "2026-11-28T00:05:00Z",
                },
            ],
            "products": [
                {
                    "ext_id": "PROD-001",
                    "sku_code": "VALVE-42",
                    "title": "High-Pressure Control Valve",
                    "unit_cost": 125.50,
                    "currency": "USD",
                    "updated_at": "2026-11-28T00:00:00Z",
                },
                {
                    "ext_id": "PROD-002",
                    "sku_code": "PUMP-99",
                    "title": "Industrial Hydraulic Pump",
                    "unit_cost": 890.00,
                    "currency": "USD",
                    "updated_at": "2026-11-28T00:02:00Z",
                },
            ],
            "inventory": [
                {
                    "ext_id": "INV-001",
                    "product_ext_id": "PROD-001",
                    "location_code": "WH-MAIN",
                    "on_hand_qty": 10,
                    "reserved_qty": 2,
                    "available_qty": 8,
                    "updated_at": "2026-11-28T00:10:00Z",
                },
                {
                    "ext_id": "INV-002",
                    "product_ext_id": "PROD-002",
                    "location_code": "WH-MAIN",
                    "on_hand_qty": 2,
                    "reserved_qty": 0,
                    "available_qty": 2,
                    "updated_at": "2026-11-28T00:10:00Z",
                },
            ],
            "orders": [
                {
                    "ext_id": "SO-1001",
                    "customer_ext_id": "CUST-001",
                    "order_number": "SO-1001",
                    "status": "confirmed",
                    "total_amount": 1882.50,
                    "currency": "USD",
                    "lines": [
                        {
                            "line_id": "L1",
                            "product_ext_id": "PROD-001",
                            "sku_code": "VALVE-42",
                            "quantity": 15,
                            "unit_price": 125.50,
                        }
                    ],
                    "updated_at": "2026-11-28T00:15:00Z",
                }
            ],
            "order_lines": [
                {
                    "ext_id": "SO-1001-L1",
                    "order_ext_id": "SO-1001",
                    "order_number": "SO-1001",
                    "line_number": 1,
                    "product_ext_id": "PROD-001",
                    "sku_code": "VALVE-42",
                    "quantity": 15,
                    "unit_price": 125.50,
                    "uom": "each",
                    "updated_at": "2026-11-28T00:15:00Z",
                }
            ],
            "vendors": [
                {
                    "ext_id": "VEND-001",
                    "vendor_code": "VEND-001",
                    "name": "Acme Test Supply",
                    "contact_email": "sales@acme-supply-test.example",
                    "currency": "USD",
                    "status": "active",
                    "updated_at": "2026-11-28T00:00:00Z",
                }
            ],
            "reservations": [],
            "purchase_orders": [],
            "goods_receipts": [
                {
                    "ext_id": "GR-001",
                    "receipt_number": "GR-TEST-001",
                    "po_ext_id": "PO-001",
                    "status": "received",
                    "received_at": "2026-11-28T01:00:00Z",
                    "lines": [
                        {
                            "line_id": "GRL-1",
                            "sku_code": "VALVE-42",
                            "received_quantity": 10,
                            "accepted_quantity": 10,
                            "rejected_quantity": 0,
                        }
                    ],
                    "updated_at": "2026-11-28T01:00:00Z",
                }
            ],
            "goods_receipt_lines": [],
        }


state = TestProviderState()


@app.middleware("http")
async def add_test_provider_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-RCH-Test-Provider"] = TEST_PROVIDER_BANNER
    return response


def _check_auth(
    authorization: str | None,
    x_api_key: str | None,
) -> dict[str, Any]:
    if x_api_key:
        if x_api_key in state.api_keys:
            return {"mode": "api_key", "subject": "api-key-client"}
        raise HTTPException(status_code=401, detail="Invalid API key")

    if not authorization:
        raise HTTPException(status_code=401, detail="Missing authentication credentials")

    if authorization.startswith("Bearer "):
        token = authorization[len("Bearer ") :].strip()
        if token in state.static_bearer_tokens:
            return {"mode": "bearer", "subject": "static-bearer"}
        meta = state.access_tokens.get(token)
        if not meta:
            raise HTTPException(status_code=401, detail="Invalid or revoked bearer token")
        if meta["expires_at"] <= time.time():
            raise HTTPException(status_code=401, detail="Access token expired")
        return {"mode": "oauth2", "subject": meta["client_id"], "scope": meta["scope"]}

    if authorization.startswith("Basic "):
        try:
            decoded = base64.b64decode(authorization[len("Basic ") :].strip()).decode("utf-8")
            username, password = decoded.split(":", 1)
        except Exception as exc:
            raise HTTPException(status_code=401, detail="Malformed Basic auth header") from exc
        if state.basic_users.get(username) == password:
            return {"mode": "basic", "subject": username}
        raise HTTPException(status_code=401, detail="Invalid Basic auth credentials")

    raise HTTPException(status_code=401, detail="Unsupported authorization scheme")


_fault_lock = threading.Lock()


def _apply_faults() -> Response | None:
    # Claim this request's fault before an artificial delay can outlive its caller.
    with _fault_lock:
        delay_ms = state.delay_ms
        resp = None
        if state.rate_limit_remaining > 0:
            state.rate_limit_remaining -= 1
            resp = JSONResponse(
                status_code=429,
                content={"error": "rate_limit_exceeded", "message": "Simulated test provider 429"},
                headers={"Retry-After": str(state.retry_after_seconds)},
            )
        elif state.malformed_remaining > 0:
            state.malformed_remaining -= 1
            resp = PlainTextResponse(
                status_code=200,
                content='{"items": [{"ext_id": "BROKEN", "truncated": ',
                media_type="application/json",
            )
    if delay_ms > 0:
        time.sleep(delay_ms / 1000.0)
    return resp


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "provider_type": TEST_PROVIDER_BANNER,
        "warning": "Local test provider only. Not a real external integration.",
    }


@app.post("/__test__/reset")
def test_reset() -> dict[str, Any]:
    with _fault_lock:
        state.reset()
    return {"reset": True, "provider_type": TEST_PROVIDER_BANNER}


@app.post("/__test__/config")
def test_config(payload: dict[str, Any]) -> dict[str, Any]:
    if "token_ttl_seconds" in payload:
        state.token_ttl_seconds = int(payload["token_ttl_seconds"])
    if "rotate_refresh_tokens" in payload:
        state.rotate_refresh_tokens = bool(payload["rotate_refresh_tokens"])
    if "metadata_discovery_enabled" in payload:
        state.metadata_discovery_enabled = bool(payload["metadata_discovery_enabled"])
    if "webhook_secret" in payload:
        state.webhook_secret = str(payload["webhook_secret"])
    return {
        "token_ttl_seconds": state.token_ttl_seconds,
        "rotate_refresh_tokens": state.rotate_refresh_tokens,
        "metadata_discovery_enabled": state.metadata_discovery_enabled,
    }


@app.post("/__test__/faults")
def test_faults(payload: dict[str, Any]) -> dict[str, Any]:
    with _fault_lock:
        if "delay_ms" in payload:
            state.delay_ms = int(payload["delay_ms"])
        if "rate_limit_remaining" in payload:
            state.rate_limit_remaining = int(payload["rate_limit_remaining"])
        if "retry_after_seconds" in payload:
            state.retry_after_seconds = int(payload["retry_after_seconds"])
        if "malformed_remaining" in payload:
            state.malformed_remaining = int(payload["malformed_remaining"])
        if "fail_write_mode" in payload:
            state.fail_write_mode = payload["fail_write_mode"]
        if "fail_write_remaining" in payload:
            state.fail_write_remaining = int(payload["fail_write_remaining"])
        return {
            "delay_ms": state.delay_ms,
            "rate_limit_remaining": state.rate_limit_remaining,
            "retry_after_seconds": state.retry_after_seconds,
            "malformed_remaining": state.malformed_remaining,
            "fail_write_mode": state.fail_write_mode,
            "fail_write_remaining": state.fail_write_remaining,
        }


@app.post("/__test__/seed/{resource_name}")
def test_seed(resource_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    items = payload.get("items", [])
    state.resources[resource_name] = list(items)
    return {"resource": resource_name, "count": len(state.resources[resource_name])}


@app.get("/__test__/writes")
def test_writes() -> dict[str, Any]:
    return {"writes": state.write_operations}


@app.post("/__test__/emit-webhook")
def test_emit_webhook(payload: dict[str, Any]) -> dict[str, Any]:
    target_url = payload["target_url"]
    event_body = payload["event"]
    valid_signature = payload.get("valid_signature", True)
    raw = json.dumps(event_body, separators=(",", ":"), sort_keys=True).encode("utf-8")
    sig = hmac.new(state.webhook_secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    if not valid_signature:
        sig = "invalid-signature-" + sig[:8]
    headers = {
        "Content-Type": "application/json",
        "X-Test-Provider-Signature": f"sha256={sig}",
        "X-RCH-Test-Provider": TEST_PROVIDER_BANNER,
    }
    resp = httpx.post(target_url, content=raw, headers=headers, timeout=10.0)
    return {"status_code": resp.status_code, "body": resp.text}


# --- OAuth 2.0 endpoints (Auth Code + PKCE, Client Credentials, Refresh, Revoke) ---


@app.get("/oauth/authorize")
def oauth_authorize(
    client_id: str,
    redirect_uri: str,
    state_param: str = Query(alias="state"),
    scope: str = "read:all",
    code_challenge: str | None = None,
    code_challenge_method: str | None = None,
) -> dict[str, Any]:
    if client_id not in state.oauth_clients:
        raise HTTPException(status_code=400, detail="Unknown client_id")
    code = f"test_code_{secrets.token_urlsafe(16)}"
    state.auth_codes[code] = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scope,
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
        "expires_at": time.time() + 120,
    }
    return {
        "code": code,
        "state": state_param,
        "redirect_uri": f"{redirect_uri}?code={code}&state={state_param}",
    }


def _issue_tokens(client_id: str, scope: str, issue_refresh: bool = True) -> dict[str, Any]:
    access_token = f"test_at_{secrets.token_urlsafe(24)}"
    expires_at = time.time() + state.token_ttl_seconds
    state.access_tokens[access_token] = {
        "client_id": client_id,
        "scope": scope,
        "expires_at": expires_at,
    }
    res: dict[str, Any] = {
        "access_token": access_token,
        "token_type": "Bearer",
        "expires_in": state.token_ttl_seconds,
        "scope": scope,
    }
    if issue_refresh:
        refresh_token = f"test_rt_{secrets.token_urlsafe(24)}"
        state.refresh_tokens[refresh_token] = {
            "client_id": client_id,
            "scope": scope,
            "active": True,
        }
        res["refresh_token"] = refresh_token
    return res


@app.post("/oauth/token")
def oauth_token(
    grant_type: str = Form(...),
    client_id: str = Form(...),
    client_secret: str | None = Form(default=None),
    code: str | None = Form(default=None),
    redirect_uri: str | None = Form(default=None),
    code_verifier: str | None = Form(default=None),
    refresh_token: str | None = Form(default=None),
    scope: str = Form(default="read:all"),
) -> dict[str, Any]:
    client = state.oauth_clients.get(client_id)
    if client is None:
        raise HTTPException(status_code=401, detail="Invalid OAuth client_id")

    if grant_type == "client_credentials":
        if client_secret != client["client_secret"]:
            raise HTTPException(status_code=401, detail="Invalid OAuth client_secret")
        return _issue_tokens(client_id, scope, issue_refresh=False)

    if grant_type == "authorization_code":
        if not code or code not in state.auth_codes:
            raise HTTPException(status_code=400, detail="Invalid authorization code")
        record = state.auth_codes.pop(code)
        if record["expires_at"] < time.time():
            raise HTTPException(status_code=400, detail="Authorization code expired")
        if record["client_id"] != client_id or record["redirect_uri"] != redirect_uri:
            raise HTTPException(status_code=400, detail="Mismatched client_id or redirect_uri")
        if record["code_challenge"]:
            if not code_verifier:
                raise HTTPException(status_code=400, detail="Missing PKCE code_verifier")
            digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
            computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
            if not hmac.compare_digest(computed, record["code_challenge"]):
                raise HTTPException(status_code=400, detail="PKCE verification failed")
        elif client_secret != client["client_secret"]:
            raise HTTPException(status_code=401, detail="Invalid OAuth client_secret")
        return _issue_tokens(client_id, record["scope"], issue_refresh=True)

    if grant_type == "refresh_token":
        if client_secret and client_secret != client["client_secret"]:
            raise HTTPException(status_code=401, detail="Invalid OAuth client_secret")
        if not refresh_token or refresh_token not in state.refresh_tokens:
            raise HTTPException(status_code=400, detail="Invalid refresh_token")
        rt_record = state.refresh_tokens[refresh_token]
        if not rt_record["active"] or rt_record["client_id"] != client_id:
            raise HTTPException(status_code=400, detail="Refresh token revoked or invalid")
        if state.rotate_refresh_tokens:
            rt_record["active"] = False
        issued = _issue_tokens(client_id, rt_record["scope"], issue_refresh=state.rotate_refresh_tokens)
        if not state.rotate_refresh_tokens:
            issued["refresh_token"] = refresh_token
        return issued

    raise HTTPException(status_code=400, detail=f"Unsupported grant_type: {grant_type}")


@app.post("/oauth/revoke")
def oauth_revoke(token: str = Form(...)) -> dict[str, Any]:
    state.access_tokens.pop(token, None)
    if token in state.refresh_tokens:
        state.refresh_tokens[token]["active"] = False
    return {"revoked": True}


# --- Metadata Discovery ---


@app.get("/meta/schema")
def meta_schema(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> dict[str, Any]:
    _check_auth(authorization, x_api_key)
    if not state.metadata_discovery_enabled:
        raise HTTPException(status_code=404, detail="Metadata discovery is disabled on this test provider")
    return {
        "provider": "generic-local-test-provider",
        "is_test_provider": True,
        "resources": [
            {
                "name": "customers",
                "endpoint": "/api/customers",
                "operations": ["read", "list", "create"],
                "fields": [
                    {"name": "ext_id", "type": "string", "required": True, "read_only": True},
                    {"name": "company_name", "type": "string", "required": True, "read_only": False},
                    {"name": "contact_email", "type": "email", "required": False, "read_only": False},
                    {"name": "currency_code", "type": "string", "required": False, "read_only": False},
                    {"name": "status", "type": "string", "required": False, "read_only": False},
                ],
                "relationships": [],
            },
            {
                "name": "products",
                "endpoint": "/api/products",
                "operations": ["read", "list"],
                "fields": [
                    {"name": "ext_id", "type": "string", "required": True, "read_only": True},
                    {"name": "sku_code", "type": "string", "required": True, "read_only": False},
                    {"name": "title", "type": "string", "required": True, "read_only": False},
                    {"name": "unit_cost", "type": "number", "required": False, "read_only": False},
                    {"name": "currency", "type": "string", "required": False, "read_only": False},
                ],
                "relationships": [],
            },
            {
                "name": "inventory",
                "endpoint": "/api/inventory",
                "operations": ["read", "list"],
                "fields": [
                    {"name": "ext_id", "type": "string", "required": True, "read_only": True},
                    {"name": "product_ext_id", "type": "string", "required": True, "read_only": False},
                    {"name": "location_code", "type": "string", "required": True, "read_only": False},
                    {"name": "on_hand_qty", "type": "number", "required": True, "read_only": True},
                    {"name": "reserved_qty", "type": "number", "required": True, "read_only": True},
                    {"name": "available_qty", "type": "number", "required": True, "read_only": True},
                ],
                "relationships": [{"field": "product_ext_id", "target_resource": "products"}],
            },
            {
                "name": "orders",
                "endpoint": "/api/orders",
                "operations": ["read", "list", "create"],
                "fields": [
                    {"name": "ext_id", "type": "string", "required": True, "read_only": True},
                    {"name": "customer_ext_id", "type": "string", "required": True, "read_only": False},
                    {"name": "order_number", "type": "string", "required": True, "read_only": False},
                    {"name": "status", "type": "string", "required": True, "read_only": False},
                    {"name": "total_amount", "type": "number", "required": True, "read_only": False},
                ],
                "relationships": [{"field": "customer_ext_id", "target_resource": "customers"}],
            },
            {
                "name": "order_lines",
                "endpoint": "/api/order-lines",
                "operations": ["read", "list"],
                "fields": [
                    {"name": "ext_id", "type": "string", "required": True, "read_only": True},
                    {"name": "order_ext_id", "type": "string", "required": True, "read_only": False},
                    {"name": "order_number", "type": "string", "required": True, "read_only": False},
                    {"name": "line_number", "type": "integer", "required": True, "read_only": False},
                    {"name": "sku_code", "type": "string", "required": True, "read_only": False},
                    {"name": "quantity", "type": "number", "required": True, "read_only": False},
                    {"name": "unit_price", "type": "number", "required": True, "read_only": False},
                ],
                "relationships": [
                    {"field": "order_ext_id", "target_resource": "orders"},
                    {"field": "sku_code", "target_resource": "products"},
                ],
            },
            {
                "name": "vendors",
                "endpoint": "/api/vendors",
                "operations": ["read", "list"],
                "fields": [
                    {"name": "ext_id", "type": "string", "required": True, "read_only": True},
                    {"name": "vendor_code", "type": "string", "required": True, "read_only": False},
                    {"name": "name", "type": "string", "required": True, "read_only": False},
                    {"name": "contact_email", "type": "email", "required": False, "read_only": False},
                    {"name": "currency", "type": "string", "required": False, "read_only": False},
                    {"name": "status", "type": "string", "required": True, "read_only": False},
                ],
                "relationships": [],
            },
            {
                "name": "reservations",
                "endpoint": "/api/reservations",
                "operations": ["read", "list", "create", "delete"],
                "fields": [
                    {"name": "ext_id", "type": "string", "required": True, "read_only": True},
                    {"name": "order_ext_id", "type": "string", "required": True, "read_only": False},
                    {"name": "product_ext_id", "type": "string", "required": True, "read_only": False},
                    {"name": "quantity", "type": "number", "required": True, "read_only": False},
                    {"name": "status", "type": "string", "required": True, "read_only": True},
                ],
                "relationships": [{"field": "product_ext_id", "target_resource": "products"}],
            },
            {
                "name": "purchase_orders",
                "endpoint": "/api/purchase-orders",
                "operations": ["read", "list", "create"],
                "fields": [
                    {"name": "ext_id", "type": "string", "required": True, "read_only": True},
                    {"name": "vendor_ext_id", "type": "string", "required": True, "read_only": False},
                    {"name": "reference_number", "type": "string", "required": True, "read_only": False},
                    {"name": "status", "type": "string", "required": True, "read_only": True},
                ],
                "relationships": [],
            },
            {
                "name": "goods_receipts",
                "endpoint": "/api/goods-receipts",
                "operations": ["read", "list", "create"],
                "fields": [
                    {"name": "ext_id", "type": "string", "required": True, "read_only": True},
                    {"name": "receipt_number", "type": "string", "required": True, "read_only": False},
                    {"name": "po_ext_id", "type": "string", "required": False, "read_only": False},
                    {"name": "status", "type": "string", "required": True, "read_only": True},
                    {"name": "received_at", "type": "string", "required": False, "read_only": False},
                ],
                "relationships": [{"field": "po_ext_id", "target_resource": "purchase_orders"}],
            },
            {
                "name": "goods_receipt_lines",
                "endpoint": "/api/goods-receipt-lines",
                "operations": ["read", "list"],
                "fields": [
                    {"name": "ext_id", "type": "string", "required": True, "read_only": True},
                    {"name": "goods_receipt_ext_id", "type": "string", "required": True, "read_only": False},
                    {"name": "sku_code", "type": "string", "required": True, "read_only": False},
                    {"name": "received_quantity", "type": "number", "required": True, "read_only": False},
                    {"name": "accepted_quantity", "type": "number", "required": False, "read_only": False},
                    {"name": "rejected_quantity", "type": "number", "required": False, "read_only": False},
                    {"name": "damaged_quantity", "type": "number", "required": False, "read_only": False},
                ],
                "relationships": [{"field": "goods_receipt_ext_id", "target_resource": "goods_receipts"}],
            },
        ],
    }


# --- Generic Resource Endpoints with Cursor & Offset Pagination and Fault Injection ---


def _list_resource(
    resource_name: str,
    limit: int,
    offset: int,
    cursor: str | None,
    authorization: str | None,
    x_api_key: str | None,
):
    _check_auth(authorization, x_api_key)
    fault = _apply_faults()
    if fault is not None:
        return fault

    items = state.resources.get(resource_name, [])
    start = int(cursor) if cursor is not None else offset
    page = items[start : start + limit]
    next_idx = start + limit
    next_cursor = str(next_idx) if next_idx < len(items) else None
    return {
        "items": page,
        "total": len(items),
        "limit": limit,
        "offset": start,
        "next_cursor": next_cursor,
    }


def _create_resource(
    resource_name: str,
    payload: dict[str, Any],
    authorization: str | None,
    x_api_key: str | None,
    idempotency_key: str | None,
):
    _check_auth(authorization, x_api_key)
    fault = _apply_faults()
    if fault is not None:
        return fault

    if idempotency_key and idempotency_key in state.idempotency_cache:
        return JSONResponse(status_code=200, content=state.idempotency_cache[idempotency_key])

    if state.fail_write_remaining > 0 and state.fail_write_mode == "reject_before_write":
        state.fail_write_remaining -= 1
        raise HTTPException(status_code=502, detail="Simulated upstream write failure before commit")

    record = dict(payload)
    record.setdefault("ext_id", f"{resource_name[:4].upper()}-{uuid.uuid4().hex[:8]}")
    record.setdefault("status", "created")
    record["idempotency_key"] = idempotency_key
    state.resources.setdefault(resource_name, []).append(record)
    state.write_operations.append(
        {"resource": resource_name, "ext_id": record["ext_id"], "idempotency_key": idempotency_key}
    )
    if idempotency_key:
        state.idempotency_cache[idempotency_key] = record

    if state.fail_write_remaining > 0 and state.fail_write_mode == "fail_after_write_uncertain":
        state.fail_write_remaining -= 1
        raise HTTPException(
            status_code=504,
            detail="Simulated gateway timeout AFTER provider committed write (uncertain outcome)",
        )

    return JSONResponse(status_code=201, content=record)


@app.get("/api/{resource_name}")
def list_any_resource(
    resource_name: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    cursor: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    normalized = resource_name.replace("-", "_")
    if normalized not in state.resources:
        raise HTTPException(status_code=404, detail=f"Resource '{resource_name}' not supported")
    return _list_resource(normalized, limit, offset, cursor, authorization, x_api_key)


@app.get("/api/{resource_name}/{ext_id}")
def get_any_resource(
    resource_name: str,
    ext_id: str,
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    _check_auth(authorization, x_api_key)
    fault = _apply_faults()
    if fault is not None:
        return fault
    normalized = resource_name.replace("-", "_")
    for item in state.resources.get(normalized, []):
        if item.get("ext_id") == ext_id or item.get("idempotency_key") == ext_id:
            return item
    raise HTTPException(status_code=404, detail="Record not found")


@app.post("/api/{resource_name}")
def create_any_resource(
    resource_name: str,
    payload: dict[str, Any],
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    normalized = resource_name.replace("-", "_")
    if normalized not in state.resources:
        raise HTTPException(status_code=404, detail=f"Resource '{resource_name}' not supported")
    return _create_resource(normalized, payload, authorization, x_api_key, idempotency_key)


@app.delete("/api/{resource_name}/{ext_id}")
def delete_any_resource(
    resource_name: str,
    ext_id: str,
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    _check_auth(authorization, x_api_key)
    normalized = resource_name.replace("-", "_")
    items = state.resources.get(normalized, [])
    remaining = [i for i in items if i.get("ext_id") != ext_id]
    if len(remaining) == len(items):
        raise HTTPException(status_code=404, detail="Record not found")
    state.resources[normalized] = remaining
    return {"deleted": True, "ext_id": ext_id}
