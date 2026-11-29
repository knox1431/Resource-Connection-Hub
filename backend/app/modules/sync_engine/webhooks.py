"""Provider-specific secure webhook verification, replay protection, rate limiting, normalization, and subscription lifecycle."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
import json
import logging
import time
import uuid
from typing import Any

from fastapi import Request
import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.crypto import decrypt_secret_dict, encrypt_secret_dict
from app.core.database import utcnow
from app.core.errors import RCHError
from app.core.messaging import get_redis_client
from app.modules.auth_manager.models import ConnectionCredential
from app.modules.connector_registry.models import ConnectorManifest
from app.modules.integration_engine.models import IntegrationConnection

logger = logging.getLogger("rch.webhooks")

HUBSPOT_EVENT_MAP: dict[str, tuple[str, str]] = {
    "contact.creation": ("contacts", "contact"),
    "contact.propertychange": ("contacts", "contact"),
    "contact.deletion": ("contacts", "contact"),
    "company.creation": ("customers", "customer"),
    "company.propertychange": ("customers", "customer"),
    "company.deletion": ("customers", "customer"),
    "deal.creation": ("orders", "sales_order"),
    "deal.propertychange": ("orders", "sales_order"),
    "deal.deletion": ("orders", "sales_order"),
    "product.creation": ("products", "product"),
    "product.propertychange": ("products", "product"),
}

ERPNEXT_DOCTYPE_MAP: dict[str, tuple[str, str]] = {
    "supplier": ("vendors", "vendor"),
    "item": ("products", "product"),
    "purchase order": ("purchase_orders", "purchase_order"),
    "purchase receipt": ("goods_receipts", "goods_receipt"),
}

TEST_PROVIDER_RESOURCE_MAP: dict[str, str] = {
    "customers": "customer",
    "contacts": "contact",
    "vendors": "vendor",
    "products": "product",
    "inventory": "inventory_balance",
    "orders": "sales_order",
    "purchase_orders": "purchase_order",
    "goods_receipts": "goods_receipt",
    "reservations": "reservation",
}


@dataclass(frozen=True)
class NormalizedWebhookEvent:
    delivery_id: str
    external_resource: str
    canonical_entity_type: str
    external_record_id: str
    payload: dict[str, Any]
    occurred_at_ms: int | None = None


def _trusted_proxies_set() -> set[str]:
    raw = get_settings().rch_trusted_proxies or ""
    return {p.strip() for p in raw.split(",") if p.strip()}


def extract_client_ip(request: Request) -> str:
    """Return client IP, honoring X-Forwarded-For only from explicitly configured trusted proxies."""
    peer_ip = request.client.host if request.client else "unknown"
    if peer_ip in _trusted_proxies_set():
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            return xff.split(",")[0].strip()
    return peer_ip


def reconstruct_request_uri(request: Request) -> str:
    """Reconstruct exact request URI for HubSpot v3 signature verification."""
    peer_ip = request.client.host if request.client else ""
    url = request.url
    if peer_ip in _trusted_proxies_set():
        raw_proto = request.headers.get("x-forwarded-proto")
        raw_host = request.headers.get("x-forwarded-host") or request.headers.get("host")
        if raw_proto and raw_host:
            proto = raw_proto.split(",")[0].strip().lower()
            host = raw_host.split(",")[0].strip()
            path_q = url.path + (f"?{url.query}" if url.query else "")
            return f"{proto}://{host}{path_q}"
    return str(url)


async def read_bounded_body(request: Request, max_bytes: int | None = None) -> bytes:
    """Stream request body up to max_bytes, raising HTTP 413 if exceeded."""
    limit = max_bytes if max_bytes is not None else get_settings().rch_webhook_max_bytes
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise RCHError(
                status_code=413,
                error_category="validation_error",
                code="webhook_payload_too_large",
                message=f"Webhook payload exceeds maximum allowed size of {limit} bytes.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def validate_content_type(headers: dict[str, str]) -> None:
    lowered = {k.lower(): v for k, v in headers.items()}
    ct = lowered.get("content-type", "").split(";")[0].strip().lower()
    if ct != "application/json":
        raise RCHError(
            status_code=415,
            error_category="validation_error",
            code="unsupported_webhook_content_type",
            message="Webhook Content-Type must be application/json.",
        )


def enforce_webhook_rate_limit(
    *,
    connection_id: uuid.UUID,
    client_ip: str,
    limit_rpm: int | None = None,
) -> None:
    """Atomic Redis rate limiting per connection and IP. Fail-closed if Redis is unavailable."""
    rpm = limit_rpm if limit_rpm is not None else get_settings().rch_webhook_rate_limit_rpm
    bucket = int(time.time() // 60)
    conn_key = f"rch:wh:rl:conn:{connection_id}:{bucket}"
    ip_key = f"rch:wh:rl:ip:{client_ip}:{bucket}"
    try:
        redis_client = get_redis_client()
        pipe = redis_client.pipeline()
        pipe.incr(conn_key)
        pipe.expire(conn_key, 65)
        pipe.incr(ip_key)
        pipe.expire(ip_key, 65)
        conn_count, _, ip_count, _ = pipe.execute()
    except Exception as exc:
        logger.error("Webhook rate-limit Redis check failed (fail-closed): %s", exc)
        raise RCHError(
            status_code=503,
            error_category="transient_error",
            code="webhook_security_unavailable",
            message="Webhook rate-limiting service is temporarily unavailable.",
        ) from exc

    if int(conn_count) > rpm or int(ip_count) > rpm * 2:
        raise RCHError(
            status_code=429,
            error_category="rate_limited",
            code="webhook_rate_limited",
            message="Webhook rate limit exceeded.",
        )


def check_and_record_replay(
    *,
    connection_id: uuid.UUID,
    replay_token: str,
    ttl_seconds: int,
) -> None:
    """Atomic Redis replay protection. Rejects already-seen (signature, timestamp) tokens within window."""
    digest = hashlib.sha256(replay_token.encode("utf-8")).hexdigest()
    key = f"rch:wh:replay:{connection_id}:{digest}"
    try:
        redis_client = get_redis_client()
        accepted = redis_client.set(key, "1", nx=True, ex=max(1, int(ttl_seconds)))
    except Exception as exc:
        logger.error("Webhook replay Redis check failed (fail-closed): %s", exc)
        raise RCHError(
            status_code=503,
            error_category="transient_error",
            code="webhook_security_unavailable",
            message="Webhook replay-protection service is temporarily unavailable.",
        ) from exc

    if not accepted:
        raise RCHError(
            status_code=401,
            error_category="authentication_error",
            code="webhook_replay_detected",
            message="Webhook request replay detected within replay window.",
        )


def release_replay_token(*, connection_id: uuid.UUID, replay_token: str | None) -> bool:
    """Release a recorded replay token if downstream validation or DB persistence rolls back.

    Retries briefly on transient Redis errors so legitimate retries are not blocked for the full TTL.
    """
    if not replay_token:
        return True
    digest = hashlib.sha256(replay_token.encode("utf-8")).hexdigest()
    key = f"rch:wh:replay:{connection_id}:{digest}"
    for attempt in range(3):
        try:
            get_redis_client().delete(key)
            return True
        except Exception as exc:
            if attempt < 2:
                time.sleep(0.05)
            else:
                logger.error(
                    "Failed to release webhook replay key after 3 attempts (conn=%s): %s",
                    connection_id,
                    exc,
                )
    return False


def _get_webhook_secret(conn: IntegrationConnection) -> str:
    extra = conn.extra_config or {}
    enc_secret = extra.get("webhook_secret_encrypted")
    if not enc_secret:
        raise RCHError(
            status_code=400,
            error_category="configuration_error",
            code="webhook_secret_not_configured",
            message="Webhook signature verification is required but no webhook secret is configured.",
        )
    secret_dict = decrypt_secret_dict(enc_secret, key_version=extra.get("webhook_secret_key_version"))
    return str(secret_dict["webhook_secret"])


def _ensure_hubspot_secret_is_not_service_key(
    db: Session, conn: IntegrationConnection, webhook_secret: str
) -> None:
    """Reject if a HubSpot Private App Service Key was mistakenly configured as the Developer Client Secret."""
    cred = db.execute(
        select(ConnectionCredential).where(
            ConnectionCredential.connection_id == conn.id,
            ConnectionCredential.organization_id == conn.organization_id,
            ConnectionCredential.status == "active",
        )
    ).scalar_one_or_none()
    if cred is None:
        return
    try:
        cred_secrets = decrypt_secret_dict(
            cred.encrypted_payload, key_version=cred.encryption_key_version
        )
    except Exception:
        return
    for k in ("api_key", "bearer_token", "access_token", "service_key"):
        val = cred_secrets.get(k)
        if val and hmac.compare_digest(str(val), webhook_secret):
            raise RCHError(
                status_code=400,
                error_category="configuration_error",
                code="hubspot_invalid_webhook_secret_type",
                message="HubSpot Private App Service Key cannot be used as Developer App Client Secret for v3 webhook verification.",
            )


def verify_provider_webhook(
    db: Session,
    *,
    conn: IntegrationConnection,
    manifest: ConnectorManifest,
    raw_body: bytes,
    headers: dict[str, str],
    http_method: str,
    request_uri: str,
) -> str | None:
    """Authenticate webhook using the provider's documented signature and timestamp/replay protocol.

    Returns the recorded replay_token (if any) so callers can release it if DB persistence fails.
    """
    lowered = {k.lower(): v for k, v in headers.items()}
    connector_key = (manifest.connector_key or "").strip().lower()
    wh_caps = manifest.webhook_capabilities or {}

    if connector_key == "hubspot-crm":
        secret = _get_webhook_secret(conn)
        _ensure_hubspot_secret_is_not_service_key(db, conn, secret)

        sig_v3 = lowered.get("x-hubspot-signature-v3", "").strip()
        ts_raw = lowered.get("x-hubspot-request-timestamp", "").strip()
        if not sig_v3 or not ts_raw:
            raise RCHError(
                status_code=401,
                error_category="authentication_error",
                code="missing_webhook_signature",
                message="Missing X-HubSpot-Signature-v3 or X-HubSpot-Request-Timestamp header.",
            )
        try:
            ts_ms = int(ts_raw)
        except ValueError as exc:
            raise RCHError(
                status_code=401,
                error_category="authentication_error",
                code="invalid_webhook_timestamp",
                message="Invalid X-HubSpot-Request-Timestamp header.",
            ) from exc

        max_age_sec = get_settings().rch_webhook_hubspot_max_age_seconds
        now_ms = int(time.time() * 1000)
        if abs(now_ms - ts_ms) > max_age_sec * 1000:
            raise RCHError(
                status_code=401,
                error_category="authentication_error",
                code="webhook_timestamp_expired",
                message="HubSpot webhook timestamp is outside the allowed 5-minute tolerance window.",
            )

        try:
            body_str = raw_body.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise RCHError(
                status_code=400,
                error_category="malformed_response",
                code="invalid_webhook_encoding",
                message="Webhook body must be valid UTF-8.",
            ) from exc
        source = f"{http_method.upper()}{request_uri}{body_str}{ts_raw}"
        expected_b64 = base64.b64encode(
            hmac.new(secret.encode("utf-8"), source.encode("utf-8"), hashlib.sha256).digest()
        ).decode("ascii")
        if not hmac.compare_digest(sig_v3, expected_b64):
            raise RCHError(
                status_code=401,
                error_category="authentication_error",
                code="invalid_webhook_signature",
                message="HubSpot v3 webhook signature verification failed.",
            )

        replay_token = f"hs:{ts_raw}:{sig_v3}"
        check_and_record_replay(
            connection_id=conn.id,
            replay_token=replay_token,
            ttl_seconds=max_age_sec,
        )
        return replay_token

    if connector_key == "erpnext-vms":
        secret = _get_webhook_secret(conn)
        provided_sig = lowered.get("x-frappe-webhook-signature", "").strip()
        if not provided_sig:
            raise RCHError(
                status_code=401,
                error_category="authentication_error",
                code="missing_webhook_signature",
                message="Missing X-Frappe-Webhook-Signature header.",
            )
        expected_b64 = base64.b64encode(
            hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).digest()
        ).decode("ascii")
        if not hmac.compare_digest(provided_sig, expected_b64):
            raise RCHError(
                status_code=401,
                error_category="authentication_error",
                code="invalid_webhook_signature",
                message="Frappe/ERPNext webhook signature verification failed.",
            )
        return None

    # Local Test Provider or generic manifest with signature verification
    if wh_caps.get("signature_verification", False):
        sig_header = str(wh_caps.get("signature_header") or "X-Test-Provider-Signature").lower()
        provided_sig = lowered.get(sig_header, "").strip()
        if not provided_sig:
            raise RCHError(
                status_code=401,
                error_category="authentication_error",
                code="missing_webhook_signature",
                message=f"Missing required {sig_header} header.",
            )
        secret = _get_webhook_secret(conn)
        expected_hex = hmac.new(
            secret.encode("utf-8"), raw_body, hashlib.sha256
        ).hexdigest()
        provided_clean = provided_sig.removeprefix("sha256=").strip()
        if not hmac.compare_digest(provided_clean, expected_hex):
            raise RCHError(
                status_code=401,
                error_category="authentication_error",
                code="invalid_webhook_signature",
                message="Webhook signature verification failed.",
            )

        # Optional timestamp & replay protection for test provider harness
        ts_raw = lowered.get("x-test-provider-timestamp", "").strip()
        if ts_raw:
            try:
                ts_sec = int(ts_raw)
            except ValueError as exc:
                raise RCHError(
                    status_code=401,
                    error_category="authentication_error",
                    code="invalid_webhook_timestamp",
                    message="Invalid X-Test-Provider-Timestamp header.",
                ) from exc
            max_age_sec = get_settings().rch_webhook_test_max_age_seconds
            if abs(int(time.time()) - ts_sec) > max_age_sec:
                raise RCHError(
                    status_code=401,
                    error_category="authentication_error",
                    code="webhook_timestamp_expired",
                    message="Webhook timestamp expired.",
                )
            replay_token = f"test:{ts_raw}:{provided_clean}"
            check_and_record_replay(
                connection_id=conn.id,
                replay_token=replay_token,
                ttl_seconds=max_age_sec,
            )
            return replay_token
    return None


def _check_cross_tenant_markers(conn: IntegrationConnection, item: dict[str, Any]) -> None:
    """Reject payloads attempting to target a different organization or HubSpot portal."""
    payload_org = item.get("organization_id")
    if payload_org is not None and str(payload_org) != str(conn.organization_id):
        raise RCHError(
            status_code=403,
            error_category="authorization_error",
            code="cross_tenant_webhook_rejected",
            message="Webhook payload organization_id does not match connection tenant.",
        )
    expected_portal = (conn.extra_config or {}).get("portal_id") or (conn.extra_config or {}).get("hub_id")
    payload_portal = item.get("portalId")
    if expected_portal is not None and payload_portal is not None and str(payload_portal) != str(expected_portal):
        raise RCHError(
            status_code=403,
            error_category="authorization_error",
            code="cross_tenant_webhook_rejected",
            message="HubSpot portalId does not match configured connection portal.",
        )


def normalize_and_validate_webhook_events(
    *,
    conn: IntegrationConnection,
    manifest: ConnectorManifest,
    raw_body: bytes,
) -> list[NormalizedWebhookEvent]:
    """Parse JSON and normalize provider-specific payloads into validated NormalizedWebhookEvent objects."""
    try:
        parsed = json.loads(raw_body.decode("utf-8"))
    except Exception as exc:
        raise RCHError(
            status_code=400,
            error_category="malformed_response",
            code="invalid_webhook_json",
            message="Webhook payload is not valid JSON.",
        ) from exc

    connector_key = (manifest.connector_key or "").strip().lower()

    if connector_key == "hubspot-crm":
        items = parsed if isinstance(parsed, list) else [parsed] if isinstance(parsed, dict) else None
        if not items:
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="invalid_webhook_payload",
                message="HubSpot webhook payload must be a non-empty JSON array of events.",
            )
        normalized: list[NormalizedWebhookEvent] = []
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                raise RCHError(
                    status_code=400,
                    error_category="validation_error",
                    code="invalid_webhook_payload",
                    message=f"HubSpot webhook item {idx} must be a JSON object.",
                )
            _check_cross_tenant_markers(conn, item)
            sub_type = str(item.get("subscriptionType") or "").strip().lower()
            if sub_type not in HUBSPOT_EVENT_MAP:
                raise RCHError(
                    status_code=400,
                    error_category="validation_error",
                    code="unsupported_webhook_event_type",
                    message=f"Unsupported HubSpot subscriptionType '{sub_type or 'missing'}'.",
                )
            ext_res, canon_type = HUBSPOT_EVENT_MAP[sub_type]
            ev_id = item.get("eventId")
            obj_id = item.get("objectId")
            if ev_id is None or obj_id is None:
                raise RCHError(
                    status_code=400,
                    error_category="validation_error",
                    code="invalid_webhook_payload",
                    message="HubSpot webhook event requires eventId and objectId.",
                )
            normalized.append(
                NormalizedWebhookEvent(
                    delivery_id=f"hs:{ev_id}",
                    external_resource=ext_res,
                    canonical_entity_type=canon_type,
                    external_record_id=str(obj_id),
                    payload=item,
                    occurred_at_ms=int(item["occurredAt"]) if item.get("occurredAt") is not None else None,
                )
            )
        return normalized

    if not isinstance(parsed, dict):
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="invalid_webhook_payload",
            message="Webhook payload must be a JSON object.",
        )

    _check_cross_tenant_markers(conn, parsed)

    if connector_key == "erpnext-vms":
        doctype = str(parsed.get("doctype") or parsed.get("doc_type") or "").strip().lower()
        if doctype not in ERPNEXT_DOCTYPE_MAP:
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="unsupported_webhook_event_type",
                message=f"Unsupported ERPNext DocType '{doctype or 'missing'}'.",
            )
        ext_res, canon_type = ERPNEXT_DOCTYPE_MAP[doctype]
        data_obj = parsed.get("data") if isinstance(parsed.get("data"), dict) else parsed
        rec_id = str(data_obj.get("name") or data_obj.get("id") or parsed.get("name") or "")
        if not rec_id:
            raise RCHError(
                status_code=400,
                error_category="validation_error",
                code="invalid_webhook_payload",
                message="ERPNext webhook payload requires document name/id.",
            )
        delivery_id = str(
            parsed.get("event_id")
            or parsed.get("delivery_id")
            or hashlib.sha256(raw_body).hexdigest()
        )
        return [
            NormalizedWebhookEvent(
                delivery_id=f"erp:{delivery_id}",
                external_resource=ext_res,
                canonical_entity_type=canon_type,
                external_record_id=rec_id,
                payload=data_obj,
            )
        ]

    # Local Test Provider / generic test harness
    supported_res = {
        str(r.get("name")).lower()
        for r in (manifest.supported_resources or [])
        if isinstance(r, dict) and r.get("name")
    } or set(TEST_PROVIDER_RESOURCE_MAP.keys())

    ext_res = str(parsed.get("resource") or "customers").strip().lower()
    if ext_res not in supported_res and ext_res not in TEST_PROVIDER_RESOURCE_MAP:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="unsupported_webhook_event_type",
            message=f"Unsupported webhook resource '{ext_res}'.",
        )
    canon_type = str(
        parsed.get("canonical_entity_type")
        or TEST_PROVIDER_RESOURCE_MAP.get(ext_res)
        or "customer"
    )
    record_payload = parsed.get("data") if isinstance(parsed.get("data"), dict) else parsed
    if isinstance(record_payload, dict):
        _check_cross_tenant_markers(conn, record_payload)
    delivery_id = str(
        parsed.get("event_id")
        or parsed.get("delivery_id")
        or hashlib.sha256(raw_body).hexdigest()
    )
    ext_record_id = str(record_payload.get("ext_id") or record_payload.get("id") or delivery_id)
    return [
        NormalizedWebhookEvent(
            delivery_id=delivery_id,
            external_resource=ext_res,
            canonical_entity_type=canon_type,
            external_record_id=ext_record_id,
            payload=record_payload,
        )
    ]


# ---------------------------------------------------------------------------
# Phase E: Provider-Accurate Webhook Subscription Lifecycle
# ---------------------------------------------------------------------------


def get_webhook_subscription_status(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
) -> dict[str, Any]:
    conn = db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.id == connection_id,
            IntegrationConnection.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    if conn is None:
        raise RCHError(
            status_code=404,
            error_category="not_found",
            code="connection_not_found",
            message=f"IntegrationConnection '{connection_id}' not found.",
        )
    manifest = db.get(ConnectorManifest, conn.connector_manifest_id)
    assert manifest is not None
    wh_caps = manifest.webhook_capabilities or {}
    extra = conn.extra_config or {}
    subs = list(extra.get("webhook_subscriptions") or [])
    active_subs = [s for s in subs if s.get("status") == "active"]
    connector_key = (manifest.connector_key or "").lower()

    if connector_key == "odoo-ims":
        limitations = [
            "Odoo 18 Community does not natively support outbound HMAC-signed webhook subscriptions."
        ]
        remote_mgmt = False
    elif connector_key == "erpnext-vms":
        limitations = [
            "ERPNext/Frappe Webhook DocTypes are configured inside ERPNext Desk; remote subscription API management is not supported."
        ]
        remote_mgmt = False
    elif connector_key == "hubspot-crm":
        limitations = [
            "HubSpot Webhook Subscriptions API requires Developer App credentials (app_id + developer_api_key + client_secret); Private App Service Keys cannot manage subscriptions."
        ]
        remote_mgmt = True
    else:
        limitations = ["Non-production Local Test Provider harness."]
        remote_mgmt = True

    return {
        "connection_id": str(conn.id),
        "connector_key": manifest.connector_key,
        "provider_supports_webhooks": bool(wh_caps.get("supported", False)),
        "remote_subscription_management_supported": remote_mgmt,
        "provider_subscription_configured": bool(extra.get("webhook_secret_encrypted")),
        "subscription_registered": len(subs) > 0,
        "subscription_active": conn.status == "active" and len(active_subs) > 0,
        "receiving_events": bool(extra.get("last_webhook_received_at")),
        "last_webhook_received_at": extra.get("last_webhook_received_at"),
        "subscriptions": subs,
        "limitations": limitations,
    }


def create_webhook_subscription(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    event_types: list[str],
    target_url: str,
    hubspot_app_id: str | None = None,
    hubspot_developer_api_key: str | None = None,
) -> dict[str, Any]:
    conn = db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.id == connection_id,
            IntegrationConnection.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    if conn is None:
        raise RCHError(
            status_code=404,
            error_category="not_found",
            code="connection_not_found",
            message=f"IntegrationConnection '{connection_id}' not found.",
        )
    manifest = db.get(ConnectorManifest, conn.connector_manifest_id)
    assert manifest is not None
    connector_key = (manifest.connector_key or "").lower()

    if connector_key == "odoo-ims" or not (manifest.webhook_capabilities or {}).get("supported", False):
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="webhooks_not_supported",
            message="This provider does not support native webhook subscriptions.",
        )

    if connector_key == "erpnext-vms":
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="remote_subscription_not_supported",
            message="ERPNext Webhook DocTypes must be configured in ERPNext Desk; remote API subscription creation is not supported.",
        )

    extra = dict(conn.extra_config or {})
    subs = list(extra.get("webhook_subscriptions") or [])
    created: list[dict[str, Any]] = []

    if connector_key == "hubspot-crm":
        if not hubspot_app_id or not hubspot_developer_api_key:
            raise RCHError(
                status_code=400,
                error_category="configuration_error",
                code="hubspot_developer_app_required",
                message="HubSpot webhook subscription management requires Developer App ID and Developer API Key (Private App Service Keys are not supported).",
            )
        if not extra.get("webhook_secret_encrypted"):
            raise RCHError(
                status_code=400,
                error_category="configuration_error",
                code="webhook_secret_not_configured",
                message="HubSpot Developer App Client Secret must be configured before registering subscriptions.",
            )
        for ev_type in event_types:
            if ev_type.lower() not in HUBSPOT_EVENT_MAP:
                raise RCHError(
                    status_code=400,
                    error_category="validation_error",
                    code="unsupported_webhook_event_type",
                    message=f"Unsupported HubSpot subscriptionType '{ev_type}'.",
                )
        with httpx.Client(timeout=15.0) as client:
            for ev_type in event_types:
                resp = client.post(
                    f"https://api.hubapi.com/webhooks/v3/{hubspot_app_id}/subscriptions",
                    params={"hapikey": hubspot_developer_api_key},
                    json={"eventType": ev_type, "active": True},
                )
                if resp.status_code >= 400:
                    raise RCHError(
                        status_code=502,
                        error_category="upstream_server_error",
                        code="hubspot_subscription_failed",
                        message=f"HubSpot subscription creation failed ({resp.status_code}).",
                    )
                body = resp.json()
                sub_rec = {
                    "id": str(body.get("id") or uuid.uuid4()),
                    "provider": "hubspot-crm",
                    "app_id": hubspot_app_id,
                    "event_type": ev_type,
                    "target_url": target_url,
                    "status": "active" if body.get("active", True) else "paused",
                    "created_at": utcnow().isoformat(),
                }
                subs.append(sub_rec)
                created.append(sub_rec)
        key_ver, enc_dev = encrypt_secret_dict({"hubspot_developer_api_key": hubspot_developer_api_key})
        extra["hubspot_app_id"] = hubspot_app_id
        extra["hubspot_dev_key_encrypted"] = enc_dev
        extra["hubspot_dev_key_version"] = key_ver
    else:
        # Local Test Provider
        for ev_type in event_types:
            sub_rec = {
                "id": str(uuid.uuid4()),
                "provider": manifest.connector_key,
                "event_type": ev_type,
                "target_url": target_url,
                "status": "active",
                "created_at": utcnow().isoformat(),
            }
            subs.append(sub_rec)
            created.append(sub_rec)

    extra["webhook_subscriptions"] = subs
    conn.extra_config = extra
    db.commit()
    return {"connection_id": str(conn.id), "created": created}


def delete_webhook_subscription(
    db: Session,
    *,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    subscription_id: str,
) -> dict[str, Any]:
    conn = db.execute(
        select(IntegrationConnection).where(
            IntegrationConnection.id == connection_id,
            IntegrationConnection.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    if conn is None:
        raise RCHError(
            status_code=404,
            error_category="not_found",
            code="connection_not_found",
            message=f"IntegrationConnection '{connection_id}' not found.",
        )
    extra = dict(conn.extra_config or {})
    subs = list(extra.get("webhook_subscriptions") or [])
    target = next((s for s in subs if str(s.get("id")) == str(subscription_id)), None)
    if target is None:
        raise RCHError(
            status_code=404,
            error_category="not_found",
            code="webhook_subscription_not_found",
            message=f"Webhook subscription '{subscription_id}' not found.",
        )

    if target.get("provider") == "hubspot-crm" and extra.get("hubspot_app_id") and extra.get("hubspot_dev_key_encrypted"):
        dev_secret = decrypt_secret_dict(
            extra["hubspot_dev_key_encrypted"], key_version=extra.get("hubspot_dev_key_version")
        )["hubspot_developer_api_key"]
        with httpx.Client(timeout=15.0) as client:
            resp = client.delete(
                f"https://api.hubapi.com/webhooks/v3/{extra['hubspot_app_id']}/subscriptions/{subscription_id}",
                params={"hapikey": dev_secret},
            )
            if resp.status_code >= 400 and resp.status_code != 404:
                raise RCHError(
                    status_code=502,
                    error_category="upstream_server_error",
                    code="hubspot_subscription_delete_failed",
                    message=f"HubSpot subscription deletion failed ({resp.status_code}).",
                )

    extra["webhook_subscriptions"] = [s for s in subs if str(s.get("id")) != str(subscription_id)]
    conn.extra_config = extra
    db.commit()
    return {"connection_id": str(conn.id), "deleted_subscription_id": subscription_id}
