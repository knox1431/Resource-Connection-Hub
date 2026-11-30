from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import logging
import time
from unittest.mock import patch
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.modules.canonical_model.models import Customer
from app.modules.integration_engine.adapters import (
    ErpNextVmsAdapter,
    HubSpotCrmAdapter,
    OdooImsAdapter,
)
from app.modules.integration_engine.models import IntegrationConnection
from app.modules.sync_engine.models import OutboxEvent, SyncEvent
from app.modules.sync_engine.service import dispatch_pending_outbox
from tests.conftest import auth_headers, register_tenant
from tests.test_module3_auth_manager import _create_conn_and_active_def


def _create_provider_conn(
    client: TestClient,
    *,
    adapter_meta_provider: str,
    base_url: str,
    auth_method: str | None = None,
    is_test_provider: bool = False,
    extra_config: dict | None = None,
) -> tuple[dict[str, str], str]:
    tenant = register_tenant(client, org_name=f"P3D Org {uuid.uuid4().hex[:6]}")
    headers = auth_headers(tenant["access_token"], tenant["active_organization"]["id"])

    if adapter_meta_provider == "hubspot-crm":
        adapter = HubSpotCrmAdapter()
    elif adapter_meta_provider == "erpnext-vms":
        adapter = ErpNextVmsAdapter()
    elif adapter_meta_provider == "odoo-ims":
        adapter = OdooImsAdapter()
    else:
        raise ValueError(adapter_meta_provider)

    chosen_auth = auth_method or adapter.provider_metadata().supported_auth_methods[0]
    manifest_payload = adapter.build_manifest_template()
    manifest_payload["is_test_provider"] = is_test_provider
    defn_payload = adapter.build_default_definition_payload(base_url)

    m = client.post(
        "/api/v1/connectors",
        headers=headers,
        json=manifest_payload,
    )
    assert m.status_code == 201, m.text

    c = client.post(
        "/api/v1/connections",
        headers=headers,
        json={
            "connector_manifest_id": m.json()["id"],
            "name": f"P3D {adapter_meta_provider} {uuid.uuid4().hex[:4]}",
            "auth_method": chosen_auth,
            "base_url": base_url,
            "extra_config": extra_config or {},
        },
    )
    assert c.status_code == 201, c.text
    conn_id = c.json()["id"]

    d = client.post(
        f"/api/v1/connections/{conn_id}/definitions",
        headers=headers,
        json=defn_payload,
    )
    assert d.status_code == 201, d.text
    act = client.post(
        f"/api/v1/connections/{conn_id}/definitions/{d.json()['id']}/activate",
        headers=headers,
    )
    assert act.status_code == 200, act.text
    return headers, conn_id


def _sign_test_hex(secret: str, raw: bytes) -> str:
    return f"sha256={hmac.new(secret.encode('utf-8'), raw, hashlib.sha256).hexdigest()}"


def _sign_hubspot_v3(secret: str, method: str, uri: str, raw: bytes, ts_ms: str) -> str:
    source = f"{method.upper()}{uri}{raw.decode('utf-8')}{ts_ms}"
    return base64.b64encode(
        hmac.new(secret.encode("utf-8"), source.encode("utf-8"), hashlib.sha256).digest()
    ).decode("ascii")


def _sign_erpnext_b64(secret: str, raw: bytes) -> str:
    return base64.b64encode(
        hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).digest()
    ).decode("ascii")


# ---------------------------------------------------------------------------
# A & E: Request Security + Local Test Provider
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def fixture_provider_dns(monkeypatch):
    """Resolve only the mocked provider host. Keep the real destination policy active."""
    import socket

    resolve = socket.getaddrinfo

    def fixture_lookup(host, port, *args, **kwargs):
        if host == "provider.fixture.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.215.14", port))]
        return resolve(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fixture_lookup)


def test_a_and_e_request_security_and_local_test_provider(
    client: TestClient, test_provider_url: str, monkeypatch, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P3D Sec Test Conn"
    )
    secret = "super-secret-p3d-test-key"
    assert (
        client.post(
            f"/api/v1/connections/{conn_id}/webhook-secret",
            headers=headers,
            json={"webhook_secret": secret},
        ).status_code
        == 200
    )

    payload = {
        "event_id": "p3d-sec-1",
        "resource": "customers",
        "canonical_entity_type": "customer",
        "data": {"ext_id": "CUST-P3D-1", "name": "Sec Corp"},
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sig = _sign_test_hex(secret, raw)
    now_ts = str(int(time.time()))

    # 1 & 34: Valid signature + valid timestamp accepted
    r_ok = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Test-Provider-Signature": sig,
            "X-Test-Provider-Timestamp": now_ts,
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["accepted"] is True

    # 6 & 37: Exact same (timestamp, signature) for already-persisted event is idempotently deduplicated
    r_same_sig_dup = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Test-Provider-Signature": sig,
            "X-Test-Provider-Timestamp": now_ts,
        },
    )
    assert r_same_sig_dup.status_code == 200
    assert r_same_sig_dup.json()["deduplicated"] is True

    # Genuine unpersisted replay attempt (token seen in Redis, no persisted SyncEvent) -> 401
    from app.modules.sync_engine.webhooks import check_and_record_replay

    unpersisted_payload = {
        "event_id": "p3d-unpersisted-replay",
        "resource": "customers",
        "canonical_entity_type": "customer",
        "data": {"ext_id": "CUST-P3D-REPLAY", "name": "Replay Corp"},
    }
    raw_up = json.dumps(unpersisted_payload, separators=(",", ":")).encode("utf-8")
    sig_up = _sign_test_hex(secret, raw_up)
    check_and_record_replay(
        connection_id=uuid.UUID(conn_id),
        replay_token=f"test:{now_ts}:{sig_up.removeprefix('sha256=')}",
        ttl_seconds=300,
    )
    r_replay = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw_up,
        headers={
            "Content-Type": "application/json",
            "X-Test-Provider-Signature": sig_up,
            "X-Test-Provider-Timestamp": now_ts,
        },
    )
    assert r_replay.status_code == 401
    assert r_replay.json()["error"]["code"] == "webhook_replay_detected"

    # 38: Duplicate event_id with fresh timestamp is deduplicated
    r_dup = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Test-Provider-Signature": sig,
            "X-Test-Provider-Timestamp": str(int(time.time()) + 1),
        },
    )
    assert r_dup.status_code == 200
    assert r_dup.json()["deduplicated"] is True

    # 2 & 35: Invalid signature rejected
    r_bad_sig = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={"Content-Type": "application/json", "X-Test-Provider-Signature": "sha256=deadbeef"},
    )
    assert r_bad_sig.status_code == 401

    # 3: Missing signature rejected
    r_no_sig = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={"Content-Type": "application/json"},
    )
    assert r_no_sig.status_code == 401

    # 36: Expired timestamp rejected
    r_exp = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Test-Provider-Signature": sig,
            "X-Test-Provider-Timestamp": str(int(time.time()) - 900),
        },
    )
    assert r_exp.status_code == 401
    assert r_exp.json()["error"]["code"] == "webhook_timestamp_expired"

    # 7: Oversized body rejected (413)
    monkeypatch.setenv("RCH_WEBHOOK_MAX_BYTES", "64")
    get_settings.cache_clear()
    try:
        r_big = client.post(
            f"/api/v1/webhooks/{conn_id}",
            content=b"{" + b'"x":"' + b"a" * 100 + b'"}',
            headers={"Content-Type": "application/json", "X-Test-Provider-Signature": "sha256=x"},
        )
        assert r_big.status_code == 413
    finally:
        monkeypatch.delenv("RCH_WEBHOOK_MAX_BYTES", raising=False)
        get_settings.cache_clear()

    # 8: Malformed JSON rejected (400)
    bad_json = b"{not-json"
    r_mal = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=bad_json,
        headers={"Content-Type": "application/json", "X-Test-Provider-Signature": _sign_test_hex(secret, bad_json)},
    )
    assert r_mal.status_code == 400

    # 9: Incorrect Content-Type rejected (415)
    r_ct = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={"Content-Type": "text/plain", "X-Test-Provider-Signature": sig},
    )
    assert r_ct.status_code == 415

    # 12: Unknown connection rejected (404)
    r_unk = client.post(
        f"/api/v1/webhooks/{uuid.uuid4()}",
        content=raw,
        headers={"Content-Type": "application/json", "X-Test-Provider-Signature": sig},
    )
    assert r_unk.status_code == 404

    # 13 & 39: Cross-tenant event injection rejected (403)
    cross_raw = json.dumps(
        {
            "event_id": "cross-1",
            "organization_id": str(uuid.uuid4()),
            "resource": "customers",
            "data": {"ext_id": "C-CROSS", "name": "Evil"},
        },
        separators=(",", ":"),
    ).encode("utf-8")
    r_cross = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=cross_raw,
        headers={"Content-Type": "application/json", "X-Test-Provider-Signature": _sign_test_hex(secret, cross_raw)},
    )
    assert r_cross.status_code == 403

    # 14: Unsupported event/resource rejected (400)
    unsup_raw = json.dumps(
        {"event_id": "unsup-1", "resource": "arbitrary_evil_table", "data": {"ext_id": "X"}},
        separators=(",", ":"),
    ).encode("utf-8")
    r_unsup = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=unsup_raw,
        headers={"Content-Type": "application/json", "X-Test-Provider-Signature": _sign_test_hex(secret, unsup_raw)},
    )
    assert r_unsup.status_code == 400

    # 10: Rate limit enforced (429)
    monkeypatch.setenv("RCH_WEBHOOK_RATE_LIMIT_RPM", "1")
    get_settings.cache_clear()
    try:
        r_rl1 = client.post(
            f"/api/v1/webhooks/{conn_id}",
            content=raw,
            headers={"Content-Type": "application/json", "X-Test-Provider-Signature": sig},
        )
        r_rl2 = client.post(
            f"/api/v1/webhooks/{conn_id}",
            content=raw,
            headers={"Content-Type": "application/json", "X-Test-Provider-Signature": sig},
        )
        assert 429 in (r_rl1.status_code, r_rl2.status_code)
    finally:
        monkeypatch.delenv("RCH_WEBHOOK_RATE_LIMIT_RPM", raising=False)
        get_settings.cache_clear()

    # 11: Inactive connection rejected (403)
    db = get_session_factory()()
    try:
        conn = db.execute(
            select(IntegrationConnection).where(IntegrationConnection.id == uuid.UUID(conn_id))
        ).scalar_one()
        conn.status = "disconnected"
        db.commit()
    finally:
        db.close()
    r_inact = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={"Content-Type": "application/json", "X-Test-Provider-Signature": sig},
    )
    assert r_inact.status_code == 403

    # 15: Secret never exposed in logs
    assert secret not in caplog.text

    # Metrics endpoint check
    m_resp = client.get("/api/v1/sync/webhooks/metrics", headers=headers)
    assert m_resp.status_code == 200
    assert m_resp.json()["accepted"] >= 1
    assert m_resp.json()["rejected"] >= 1


# ---------------------------------------------------------------------------
# B: HubSpot v3 Signature, Batch Array, Proxy URI, Service Key Rejection
# ---------------------------------------------------------------------------


def test_b_hubspot_v3_webhooks_and_subscriptions(
    client: TestClient, monkeypatch
) -> None:
    headers, conn_id = _create_provider_conn(
        client,
        adapter_meta_provider="hubspot-crm",
        base_url="https://api.hubapi.com",
        auth_method="bearer_token",
    )
    # Store a Private App Service Key as connection credential
    service_key = "pat-na1-service-key-secret-value"
    assert (
        client.post(
            f"/api/v1/connections/{conn_id}/credentials",
            headers=headers,
            json={"bearer_token": service_key},
        ).status_code
        == 201
    )

    # 23: Configuring Private App Service Key as webhook Client Secret is rejected when verifying
    assert (
        client.post(
            f"/api/v1/connections/{conn_id}/webhook-secret",
            headers=headers,
            json={"webhook_secret": service_key},
        ).status_code
        == 200
    )
    hs_batch = [
        {
            "eventId": 1001,
            "subscriptionId": 42,
            "portalId": 99999,
            "occurredAt": int(time.time() * 1000),
            "subscriptionType": "contact.creation",
            "attemptNumber": 0,
            "objectId": 501,
        },
        {
            "eventId": 1002,
            "subscriptionId": 42,
            "portalId": 99999,
            "occurredAt": int(time.time() * 1000),
            "subscriptionType": "company.propertyChange",
            "attemptNumber": 0,
            "objectId": 601,
        },
    ]
    raw = json.dumps(hs_batch, separators=(",", ":")).encode("utf-8")
    ts_ms = str(int(time.time() * 1000))
    uri = f"http://testserver/api/v1/webhooks/{conn_id}"

    r_svc_key = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-HubSpot-Signature-v3": _sign_hubspot_v3(service_key, "POST", uri, raw, ts_ms),
            "X-HubSpot-Request-Timestamp": ts_ms,
        },
    )
    assert r_svc_key.status_code == 400
    assert r_svc_key.json()["error"]["code"] == "hubspot_invalid_webhook_secret_type"

    # Configure distinct Developer App Client Secret
    client_secret = "hs-dev-app-client-secret-12345"
    assert (
        client.post(
            f"/api/v1/connections/{conn_id}/webhook-secret",
            headers=headers,
            json={"webhook_secret": client_secret},
        ).status_code
        == 200
    )

    # 17: Incorrect v3 signature rejected
    r_bad = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-HubSpot-Signature-v3": "aW52YWxpZA==",
            "X-HubSpot-Request-Timestamp": ts_ms,
        },
    )
    assert r_bad.status_code == 401

    # 4 & 19: Expired HubSpot timestamp rejected (> 5 min)
    old_ts = str(int((time.time() - 400) * 1000))
    r_old = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-HubSpot-Signature-v3": _sign_hubspot_v3(client_secret, "POST", uri, raw, old_ts),
            "X-HubSpot-Request-Timestamp": old_ts,
        },
    )
    assert r_old.status_code == 401
    assert r_old.json()["error"]["code"] == "webhook_timestamp_expired"

    # 16, 18, 20, 21: Valid Base64 v3 signature + JSON array batch accepted & independent SyncEvents created
    r_ok = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-HubSpot-Signature-v3": _sign_hubspot_v3(client_secret, "POST", uri, raw, ts_ms),
            "X-HubSpot-Request-Timestamp": ts_ms,
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["events_enqueued"] == 2
    assert len(r_ok.json()["event_ids"]) == 2

    # 22: Duplicate eventId deduplicated with fresh timestamp
    ts_ms_2 = str(int(time.time() * 1000) + 5)
    r_dup = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-HubSpot-Signature-v3": _sign_hubspot_v3(client_secret, "POST", uri, raw, ts_ms_2),
            "X-HubSpot-Request-Timestamp": ts_ms_2,
        },
    )
    assert r_dup.status_code == 200
    assert r_dup.json()["deduplicated"] is True

    # 24: Trusted proxy URI reconstruction
    monkeypatch.setenv("RCH_TRUSTED_PROXIES", "testclient")
    get_settings.cache_clear()
    try:
        proxied_uri = f"https://hooks.rch.example.com/api/v1/webhooks/{conn_id}"
        ts_ms_3 = str(int(time.time() * 1000) + 10)
        r_proxy = client.post(
            f"/api/v1/webhooks/{conn_id}",
            content=raw,
            headers={
                "Content-Type": "application/json",
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "hooks.rch.example.com",
                "X-HubSpot-Signature-v3": _sign_hubspot_v3(client_secret, "POST", proxied_uri, raw, ts_ms_3),
                "X-HubSpot-Request-Timestamp": ts_ms_3,
            },
        )
        assert r_proxy.status_code == 200
    finally:
        monkeypatch.delenv("RCH_TRUSTED_PROXIES", raising=False)
        get_settings.cache_clear()

    # Subscription lifecycle: missing Developer App credentials rejected
    r_sub_no_app = client.post(
        f"/api/v1/connections/{conn_id}/webhook-subscriptions",
        headers=headers,
        json={"event_types": ["contact.creation"], "target_url": "https://hooks.rch.example.com/wh"},
    )
    assert r_sub_no_app.status_code == 400
    assert r_sub_no_app.json()["error"]["code"] == "hubspot_developer_app_required"


# ---------------------------------------------------------------------------
# C: ERPNext / Frappe Base64 HMAC Verification
# ---------------------------------------------------------------------------


def test_c_erpnext_frappe_webhook_verification(client: TestClient) -> None:
    headers, conn_id = _create_provider_conn(
        client,
        adapter_meta_provider="erpnext-vms",
        base_url="https://provider.fixture.test",
    )
    secret = "erpnext-frappe-webhook-secret"
    assert (
        client.post(
            f"/api/v1/connections/{conn_id}/webhook-secret",
            headers=headers,
            json={"webhook_secret": secret},
        ).status_code
        == 200
    )

    payload = {
        "doctype": "Supplier",
        "event_id": "erp-sup-001",
        "data": {"name": "SUP-001", "supplier_name": "Frappe Vendor Ltd"},
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=False).encode("utf-8")

    # 25 & 28: Correct Frappe Base64 HMAC over exact raw bytes accepted
    r_ok = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Frappe-Webhook-Signature": _sign_erpnext_b64(secret, raw),
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["deduplicated"] is False

    # 29: Duplicate delivery deduplicated (durable event identity without timestamp header)
    r_dup = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Frappe-Webhook-Signature": _sign_erpnext_b64(secret, raw),
        },
    )
    assert r_dup.status_code == 200
    assert r_dup.json()["deduplicated"] is True

    # 26 & 27: Invalid / missing signature rejected
    assert (
        client.post(
            f"/api/v1/webhooks/{conn_id}",
            content=raw,
            headers={"Content-Type": "application/json", "X-Frappe-Webhook-Signature": "bad"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            f"/api/v1/webhooks/{conn_id}",
            content=raw,
            headers={"Content-Type": "application/json"},
        ).status_code
        == 401
    )

    # Remote subscription creation is accurately rejected as unsupported by ERPNext
    r_sub = client.post(
        f"/api/v1/connections/{conn_id}/webhook-subscriptions",
        headers=headers,
        json={"event_types": ["Supplier"], "target_url": "https://hooks.rch.example.com/wh"},
    )
    assert r_sub.status_code == 400
    assert r_sub.json()["error"]["code"] == "remote_subscription_not_supported"


# ---------------------------------------------------------------------------
# D: Odoo Community Native Webhooks Disabled
# ---------------------------------------------------------------------------


def test_d_odoo_native_webhooks_disabled_polling_intact(client: TestClient) -> None:
    meta = OdooImsAdapter().provider_metadata()
    assert meta.supports_webhooks is False
    assert meta.webhook_signature_header is None
    assert meta.supports_polling is True

    headers, conn_id = _create_provider_conn(
        client,
        adapter_meta_provider="odoo-ims",
        base_url="https://provider.fixture.test",
        extra_config={"database": "rch_odoo", "hosting_type": "self_hosted_community"},
    )
    raw = json.dumps({"event_id": "odoo-1", "data": {"id": 1}}).encode("utf-8")
    r_wh = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={"Content-Type": "application/json"},
    )
    assert r_wh.status_code == 400
    assert r_wh.json()["error"]["code"] == "webhooks_not_supported"

    sub_status = client.get(f"/api/v1/connections/{conn_id}/webhook-subscriptions", headers=headers).json()
    assert sub_status["provider_supports_webhooks"] is False
    assert sub_status["remote_subscription_management_supported"] is False


# ---------------------------------------------------------------------------
# F: Durable Event Processing & Concurrency
# ---------------------------------------------------------------------------


def test_f_durable_processing_outage_and_concurrent_duplicates(
    client: TestClient, test_provider_url: str, test_db_url: str, monkeypatch
) -> None:
    monkeypatch.setenv("RCH_SYNC_INLINE_IN_TESTS", "false")
    get_settings.cache_clear()
    try:
        headers, conn_id = _create_conn_and_active_def(
            client, test_provider_url, auth_method="api_key", conn_name="P3D Durable Conn"
        )
        secret = "p3d-durable-secret"
        client.post(
            f"/api/v1/connections/{conn_id}/webhook-secret",
            headers=headers,
            json={"webhook_secret": secret},
        )
        org_id = uuid.UUID(headers["X-Organization-ID"])

        payload = {
            "event_id": "dur-p3d-1",
            "resource": "customers",
            "canonical_entity_type": "customer",
            "data": {"ext_id": "CUST-DUR-1", "name": "Durable Corp"},
        }
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        sig = _sign_test_hex(secret, raw)

        # 40, 41, 43: RabbitMQ failure during ingest still persists SyncEvent + OutboxEvent durably and recovers
        with patch(
            "app.modules.sync_engine.service.publish_sync_message",
            side_effect=ConnectionError("RabbitMQ offline"),
        ):
            r = client.post(
                f"/api/v1/webhooks/{conn_id}",
                content=raw,
                headers={"Content-Type": "application/json", "X-Test-Provider-Signature": sig},
            )
            assert r.status_code == 200
            ev_id = uuid.UUID(r.json()["event_id"])

        db = get_session_factory()()
        try:
            ev = db.execute(select(SyncEvent).where(SyncEvent.id == ev_id)).scalar_one()
            ob = db.execute(
                select(OutboxEvent).where(OutboxEvent.aggregate_id == ev_id)
            ).scalar_one()
            assert ev.status == "pending"
            assert ob.publish_attempts >= 1
            assert dispatch_pending_outbox(db, limit=10) == 1
        finally:
            db.close()

        # 50: Concurrent duplicate webhook deliveries do not produce duplicate SyncEvents or Customers
        payload_conc = {
            "event_id": "dur-p3d-conc",
            "resource": "customers",
            "canonical_entity_type": "customer",
            "data": {"ext_id": "CUST-CONC-1", "name": "Concurrent Corp"},
        }
        raw_c = json.dumps(payload_conc, separators=(",", ":")).encode("utf-8")
        sig_c = _sign_test_hex(secret, raw_c)

        def _send() -> int:
            return client.post(
                f"/api/v1/webhooks/{conn_id}",
                content=raw_c,
                headers={"Content-Type": "application/json", "X-Test-Provider-Signature": sig_c},
            ).status_code

        with ThreadPoolExecutor(max_workers=4) as pool:
            codes = list(pool.map(lambda _: _send(), range(4)))
        assert all(c == 200 for c in codes)

        db = get_session_factory()()
        try:
            evs = (
                db.execute(
                    select(SyncEvent).where(
                        SyncEvent.organization_id == org_id,
                        SyncEvent.dedup_key == "wh:dur-p3d-conc",
                    )
                )
                .scalars()
                .all()
            )
            assert len(evs) == 1
        finally:
            db.close()
    finally:
        monkeypatch.delenv("RCH_SYNC_INLINE_IN_TESTS", raising=False)
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# Phase 3D.1: Replay Rollback, Subscription/Metrics Authz, HubSpot URI Edge Cases
# ---------------------------------------------------------------------------


def test_3d1_db_failure_releases_replay_key_and_allows_legitimate_retry(
    client: TestClient, test_provider_url: str
) -> None:
    headers, conn_id = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P3D1 Replay Rollback"
    )
    secret = "p3d1-rollback-secret"
    client.post(
        f"/api/v1/connections/{conn_id}/webhook-secret",
        headers=headers,
        json={"webhook_secret": secret},
    )
    payload = {
        "event_id": "p3d1-db-fail-1",
        "resource": "customers",
        "canonical_entity_type": "customer",
        "data": {"ext_id": "C-P3D1-1", "name": "Rollback Safe Co"},
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sig = _sign_test_hex(secret, raw)
    ts = str(int(time.time()))

    # Simulate DB failure after signature & replay key check
    with patch(
        "app.modules.sync_engine.service.enqueue_sync_event",
        side_effect=RuntimeError("Simulated DB connection drop"),
    ):
        try:
            r_fail = client.post(
                f"/api/v1/webhooks/{conn_id}",
                content=raw,
                headers={
                    "Content-Type": "application/json",
                    "X-Test-Provider-Signature": sig,
                    "X-Test-Provider-Timestamp": ts,
                },
            )
            assert r_fail.status_code >= 500
        except RuntimeError:
            pass

    # Legitimate retry with the SAME (timestamp, signature) MUST succeed because replay key was released
    r_retry = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Test-Provider-Signature": sig,
            "X-Test-Provider-Timestamp": ts,
        },
    )
    assert r_retry.status_code == 200, r_retry.text
    assert r_retry.json()["accepted"] is True
    assert r_retry.json()["deduplicated"] is False


def test_3d1_subscription_and_metrics_authorization_and_cross_tenant(
    client: TestClient, test_provider_url: str
) -> None:
    headers_a, conn_a = _create_conn_and_active_def(
        client, test_provider_url, auth_method="api_key", conn_name="P3D1 Authz Org A"
    )
    client.post(
        f"/api/v1/connections/{conn_a}/webhook-secret",
        headers=headers_a,
        json={"webhook_secret": "org-a-secret-123"},
    )
    sub_create = client.post(
        f"/api/v1/connections/{conn_a}/webhook-subscriptions",
        headers=headers_a,
        json={"event_types": ["customers"], "target_url": "https://hooks.rch.example.com/a"},
    )
    assert sub_create.status_code == 201
    sub_id = sub_create.json()["created"][0]["id"]

    # Send 1 valid webhook for Org A
    raw = json.dumps({"event_id": "authz-a-1", "resource": "customers", "data": {"ext_id": "A1"}}).encode()
    client.post(
        f"/api/v1/webhooks/{conn_a}",
        content=raw,
        headers={"Content-Type": "application/json", "X-Test-Provider-Signature": _sign_test_hex("org-a-secret-123", raw)},
    )

    # Org B user cannot access Org A subscriptions or metrics
    tenant_b = register_tenant(client, org_name=f"P3D1 Org B {uuid.uuid4().hex[:6]}")
    headers_b = auth_headers(tenant_b["access_token"], tenant_b["active_organization"]["id"])

    assert (
        client.get(f"/api/v1/connections/{conn_a}/webhook-subscriptions", headers=headers_b).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/connections/{conn_a}/webhook-subscriptions",
            headers=headers_b,
            json={"event_types": ["customers"], "target_url": "https://evil.example.com"},
        ).status_code
        == 404
    )
    assert (
        client.delete(
            f"/api/v1/connections/{conn_a}/webhook-subscriptions/{sub_id}",
            headers=headers_b,
        ).status_code
        == 404
    )

    # Org B metrics must NOT include Org A events
    metrics_b = client.get("/api/v1/sync/webhooks/metrics", headers=headers_b)
    assert metrics_b.status_code == 200
    assert metrics_b.json()["total_received"] == 0
    assert metrics_b.json()["subscription_health"] == []

    # Unauthenticated requests rejected
    assert client.get("/api/v1/sync/webhooks/metrics").status_code == 401
    assert client.get(f"/api/v1/connections/{conn_a}/webhook-subscriptions").status_code == 401


def test_3d1_hubspot_uri_query_multihop_proxy_and_untrusted_spoof(
    client: TestClient, monkeypatch
) -> None:
    headers, conn_id = _create_provider_conn(
        client,
        adapter_meta_provider="hubspot-crm",
        base_url="https://api.hubapi.com",
        auth_method="bearer_token",
    )
    client_secret = "hs-uri-edge-secret-12345"
    client.post(
        f"/api/v1/connections/{conn_id}/webhook-secret",
        headers=headers,
        json={"webhook_secret": client_secret},
    )
    raw = json.dumps(
        [
            {
                "eventId": 9001,
                "subscriptionId": 1,
                "portalId": 123,
                "occurredAt": int(time.time() * 1000),
                "subscriptionType": "contact.creation",
                "attemptNumber": 0,
                "objectId": 701,
            }
        ],
        separators=(",", ":"),
    ).encode("utf-8")

    # 1. Untrusted client spoofing X-Forwarded-Host must NOT be trusted for URI reconstruction
    ts1 = str(int(time.time() * 1000))
    spoofed_uri = f"https://spoofed.attacker.com/api/v1/webhooks/{conn_id}"
    r_spoof = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "spoofed.attacker.com",
            "X-HubSpot-Signature-v3": _sign_hubspot_v3(client_secret, "POST", spoofed_uri, raw, ts1),
            "X-HubSpot-Request-Timestamp": ts1,
        },
    )
    assert r_spoof.status_code == 401

    # 2. Trusted multi-hop proxy + query string URI reconstruction succeeds
    monkeypatch.setenv("RCH_TRUSTED_PROXIES", "testclient")
    get_settings.cache_clear()
    try:
        ts2 = str(int(time.time() * 1000) + 5)
        expected_uri = f"https://hooks.rch.example.com/api/v1/webhooks/{conn_id}?source=hs"
        r_ok = client.post(
            f"/api/v1/webhooks/{conn_id}?source=hs",
            content=raw,
            headers={
                "Content-Type": "application/json",
                "X-Forwarded-Proto": "https, http",
                "X-Forwarded-Host": "hooks.rch.example.com, internal-lb",
                "X-HubSpot-Signature-v3": _sign_hubspot_v3(client_secret, "POST", expected_uri, raw, ts2),
                "X-HubSpot-Request-Timestamp": ts2,
            },
        )
        assert r_ok.status_code == 200, r_ok.text
    finally:
        monkeypatch.delenv("RCH_TRUSTED_PROXIES", raising=False)
        get_settings.cache_clear()


def test_3d2_hubspot_same_sig_retry_and_release_replay_recovery(
    client: TestClient,
) -> None:
    from app.modules.sync_engine.webhooks import release_replay_token

    headers, conn_id = _create_provider_conn(
        client,
        adapter_meta_provider="hubspot-crm",
        base_url="https://api.hubapi.com",
        auth_method="bearer_token",
    )
    client_secret = "hs-3d2-retry-secret-12345"
    client.post(
        f"/api/v1/connections/{conn_id}/webhook-secret",
        headers=headers,
        json={"webhook_secret": client_secret},
    )
    batch = [
        {
            "eventId": 99001,
            "subscriptionId": 1,
            "portalId": 555,
            "occurredAt": int(time.time() * 1000),
            "subscriptionType": "contact.creation",
            "attemptNumber": 0,
            "objectId": 8801,
        }
    ]
    raw = json.dumps(batch, separators=(",", ":")).encode("utf-8")
    ts_ms = str(int(time.time() * 1000))
    uri = f"http://testserver/api/v1/webhooks/{conn_id}"
    sig = _sign_hubspot_v3(client_secret, "POST", uri, raw, ts_ms)

    # 1. Original request persisted
    r1 = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-HubSpot-Signature-v3": sig,
            "X-HubSpot-Request-Timestamp": ts_ms,
        },
    )
    assert r1.status_code == 200
    assert r1.json()["deduplicated"] is False

    # 2. Exact same request retried with SAME timestamp & signature (lost ack) -> 200 deduplicated
    r2 = client.post(
        f"/api/v1/webhooks/{conn_id}",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-HubSpot-Signature-v3": sig,
            "X-HubSpot-Request-Timestamp": ts_ms,
        },
    )
    assert r2.status_code == 200
    assert r2.json()["deduplicated"] is True

    # 3. release_replay_token retries transient Redis error and succeeds
    class _FlakyRedis:
        def __init__(self) -> None:
            self.calls = 0

        def delete(self, _key: str) -> int:
            self.calls += 1
            if self.calls == 1:
                raise ConnectionError("Transient Redis blip")
            return 1

    flaky = _FlakyRedis()
    with patch("app.modules.sync_engine.webhooks.get_redis_client", return_value=flaky):
        assert release_replay_token(connection_id=uuid.UUID(conn_id), replay_token="tok-1") is True
    assert flaky.calls == 2
