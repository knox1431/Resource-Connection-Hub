"""Phase 3: Multi-Tenant Bring-Your-Own-Telegram-Bot (BYOB) Integration Tests."""
from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import get_session_factory
from app.modules.audit.models import AuditEvent
from app.modules.telegram.models import TenantTelegramIntegration
from app.modules.telegram.service import notify_tenant_event
from tests.conftest import auth_headers, register_tenant


def _mock_tg_httpx(*, get_resp=None, post_resp=None, post_fn=None):
    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, *args, **kwargs):
            return get_resp

        def post(self, url, *args, **kwargs):
            if post_fn is not None:
                return post_fn(url, *args, **kwargs)
            return post_resp

    return _FakeClient


def _setup_tenant_bot(
    client: TestClient,
    headers: dict[str, str],
    *,
    bot_token: str,
    bot_id: str,
    bot_username: str,
    chat_id: str,
    chat_type: str = "group",
    chat_title: str = "Ops Group",
):
    get_me_resp = MagicMock(status_code=200)
    get_me_resp.json.return_value = {
        "ok": True,
        "result": {"id": int(bot_id), "is_bot": True, "first_name": bot_username, "username": bot_username},
    }
    with patch("app.modules.telegram.service.httpx.Client", _mock_tg_httpx(get_resp=get_me_resp)):
        bot_resp = client.post(
            "/api/v1/telegram/bot/connect",
            headers=headers,
            json={"bot_token": bot_token},
        )
    assert bot_resp.status_code == 200, bot_resp.text
    bot_data = bot_resp.json()
    assert bot_token not in bot_resp.text
    assert bot_data["bot_username"] == bot_username
    webhook_secret = bot_data["webhook_secret_once"]
    integration_id = bot_data["id"]

    get_chat_resp = MagicMock(status_code=200)
    get_chat_resp.json.return_value = {
        "ok": True,
        "result": {"id": int(chat_id), "type": chat_type, "title": chat_title},
    }
    with patch("app.modules.telegram.service.httpx.Client", _mock_tg_httpx(post_resp=get_chat_resp)):
        chat_resp = client.post(
            "/api/v1/telegram/chat/connect",
            headers=headers,
            json={"chat_id": chat_id, "chat_type": chat_type, "chat_title": chat_title},
        )
    assert chat_resp.status_code == 200, chat_resp.text

    pref_resp = client.put(
        "/api/v1/telegram/preferences",
        headers=headers,
        json={"is_enabled": True},
    )
    assert pref_resp.status_code == 200, pref_resp.text
    return integration_id, webhook_secret


def test_byob_invalid_token_and_no_global_fallback(client: TestClient):
    tenant = register_tenant(client, org_name="NoBot Org")
    headers = auth_headers(tenant["access_token"])

    # Unconfigured tenant returns configured=False (no global fallback)
    status_resp = client.get("/api/v1/telegram/integration", headers=headers)
    assert status_resp.status_code == 200
    assert status_resp.json()["configured"] is False
    assert status_resp.json()["status"] == "not_configured"

    # Invalid bot token rejected cleanly without leaking token
    bad_token = "999999:INVALID_SECRET_TOKEN_VALUE"
    bad_resp = MagicMock(status_code=401)
    bad_resp.json.return_value = {"ok": False, "error_code": 401, "description": "Unauthorized"}
    with patch("app.modules.telegram.service.httpx.Client", _mock_tg_httpx(get_resp=bad_resp)):
        conn_resp = client.post(
            "/api/v1/telegram/bot/connect",
            headers=headers,
            json={"bot_token": bad_token},
        )
    assert conn_resp.status_code == 400
    assert bad_token not in conn_resp.text


def test_byob_encryption_chat_discovery_test_rotation_and_disconnect(client: TestClient):
    tenant = register_tenant(client, org_name="Apex Manufacturing")
    headers = auth_headers(tenant["access_token"])
    raw_token = "111111:APEX_SECRET_BOT_TOKEN_1234"

    integration_id, _ = _setup_tenant_bot(
        client,
        headers,
        bot_token=raw_token,
        bot_id="111111",
        bot_username="apex_ops_bot",
        chat_id="-100111222333",
        chat_type="group",
        chat_title="Apex Ops Group",
    )

    # Verify encrypted at rest in DB (raw token never stored in plaintext)
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        row = db.get(TenantTelegramIntegration, uuid.UUID(integration_id))
        assert row is not None
        assert row.encrypted_bot_token is not None
        assert raw_token not in row.encrypted_bot_token
        assert row.token_last4 == "1234"

    # GET integration never returns raw token
    get_resp = client.get("/api/v1/telegram/integration", headers=headers)
    assert get_resp.status_code == 200
    assert raw_token not in get_resp.text
    assert get_resp.json()["token_masked"] == "••••1234"

    # Chat discovery via getUpdates
    updates_resp = MagicMock(status_code=200)
    updates_resp.json.return_value = {
        "ok": True,
        "result": [
            {"update_id": 1, "message": {"chat": {"id": 555001, "type": "private", "first_name": "Alice"}, "text": "hi"}}
        ],
    }
    with patch("app.modules.telegram.service.httpx.Client", _mock_tg_httpx(post_resp=updates_resp)):
        disc_resp = client.post("/api/v1/telegram/chat/discover", headers=headers)
    assert disc_resp.status_code == 200
    assert disc_resp.json()[0]["chat_id"] == "555001"

    # Test notification success & failure handling
    ok_send = MagicMock(status_code=200)
    ok_send.json.return_value = {"ok": True, "result": {"message_id": 10}}
    with patch("app.modules.telegram.service.httpx.Client", _mock_tg_httpx(post_resp=ok_send)):
        test_resp = client.post("/api/v1/telegram/test", headers=headers)
    assert test_resp.status_code == 200
    assert test_resp.json()["delivered"] is True

    # Failure handling updates last_error without crashing
    fail_send = MagicMock(status_code=400)
    fail_send.json.return_value = {"ok": False, "description": "Bad Request: chat not found"}
    with patch("app.modules.telegram.service.httpx.Client", _mock_tg_httpx(post_resp=fail_send)):
        fail_resp = client.post("/api/v1/telegram/test", headers=headers)
    assert fail_resp.status_code == 502

    # Disconnect clears token & disables integration
    disc_bot = client.post("/api/v1/telegram/bot/disconnect", headers=headers)
    assert disc_bot.status_code == 200
    assert disc_bot.json()["configured"] is False
    assert disc_bot.json()["status"] == "disconnected"
    assert disc_bot.json()["is_enabled"] is False


def test_byob_multi_tenant_isolation_and_authorized_workflow_approval(client: TestClient):
    t_apex = register_tenant(client, org_name="Apex Tenant", email="apex_admin@example.com")
    t_north = register_tenant(client, org_name="Northstar Tenant", email="north_admin@example.com")
    h_apex = auth_headers(t_apex["access_token"])
    h_north = auth_headers(t_north["access_token"])

    apex_int_id, apex_secret = _setup_tenant_bot(
        client,
        h_apex,
        bot_token="222222:APEX_BOT_TOKEN_9999",
        bot_id="222222",
        bot_username="apex_bot",
        chat_id="-100222",
    )
    north_int_id, north_secret = _setup_tenant_bot(
        client,
        h_north,
        bot_token="333333:NORTH_BOT_TOKEN_8888",
        bot_id="333333",
        bot_username="north_bot",
        chat_id="-100333",
    )

    # Create a shortage workflow in Apex Tenant
    manifest_resp = client.post(
        "/api/v1/connectors",
        headers=h_apex,
        json={
            "connector_key": "generic-local-test-provider",
            "provider_name": "Test Provider",
            "product_name": "Test Provider",
            "product_version": "1.0",
            "connector_version": "1.0.0",
            "category": "erp",
            "auth_methods": ["api_key"],
            "supported_resources": [
                {"name": "inventory", "endpoint_path": "/api/inventory", "operations": ["read", "list"]},
                {"name": "reservations", "endpoint_path": "/api/reservations", "operations": ["read", "list", "create", "delete", "compensate"], "supports_write": True, "supports_delete": True, "supports_compensation": True},
                {"name": "purchase_orders", "endpoint_path": "/api/purchase-orders", "operations": ["read", "list", "create"], "supports_write": True},
            ],
            "supported_operations": ["read", "list", "create", "delete", "compensate"],
            "read_write_capabilities": {
                "inventory": {"read": True, "write": False},
                "reservations": {"read": True, "write": True, "delete": True, "compensate": True},
                "purchase_orders": {"read": True, "write": True},
            },
            "pagination_capabilities": {"strategies": ["cursor"]},
            "webhook_capabilities": {"supported": False},
            "polling_capabilities": {"supported": True},
            "rate_limit_behavior": {"requests_per_minute": 100},
        },
    )
    assert manifest_resp.status_code in (200, 201), manifest_resp.text
    manifest = manifest_resp.json()
    with patch("app.modules.integration_engine.service.validate_outbound_url", side_effect=lambda u, **kw: u):
        conn_resp = client.post(
            "/api/v1/connections",
            headers=h_apex,
            json={
                "connector_manifest_id": manifest["id"],
                "name": "Apex Test ERP",
                "base_url": "http://localhost:8100",
                "auth_method": "api_key",
                "is_test_provider": True,
            },
        )
        assert conn_resp.status_code == 201, conn_resp.text
        conn = conn_resp.json()
        client.post(f"/api/v1/connections/{conn['id']}/credentials", headers=h_apex, json={"api_key": "test-api-key-valid"})
        client.post(f"/api/v1/connections/{conn['id']}/definitions/from-adapter", headers=h_apex)

    prod = client.post(
        "/api/v1/canonical/products",
        headers=h_apex,
        json={"sku": "TG-SKU-1", "name": "Sensor", "uom": "ea", "unit_cost": "10.00", "currency": "USD"},
    ).json()
    loc = client.post(
        "/api/v1/canonical/inventory-locations",
        headers=h_apex,
        json={"code": "WH-TG", "name": "TG Warehouse", "location_type": "warehouse"},
    ).json()
    client.put(
        "/api/v1/canonical/inventory-balances",
        headers=h_apex,
        json={"product_id": prod["id"], "location_id": loc["id"], "on_hand_qty": "0", "reserved_qty": "0", "available_qty": "0", "uom": "ea"},
    )
    vendor = client.post(
        "/api/v1/canonical/vendors",
        headers=h_apex,
        json={"vendor_code": "V-TG-1", "name": "TG Vendor", "currency": "USD"},
    ).json()
    so = client.post(
        "/api/v1/canonical/sales-orders",
        headers=h_apex,
        json={
            "order_number": "SO-TG-1",
            "status": "pending",
            "total_amount": "50.00",
            "currency": "USD",
            "lines": [{"line_number": 1, "product_id": prod["id"], "sku": "TG-SKU-1", "quantity": "5", "unit_price": "10.00"}],
        },
    ).json()

    sent_calls: list[str] = []

    def _capture_post(url, *args, **kwargs):
        sent_calls.append(str(url))
        r = MagicMock(status_code=200)
        r.json.return_value = {"ok": True, "result": {"message_id": 1}}
        return r

    with (
        patch("app.modules.telegram.service.httpx.Client", _mock_tg_httpx(post_fn=_capture_post)),
        patch("app.modules.workflow_engine.service.execute_connection_request", return_value=MagicMock(data={"ext_id": "PO-EXT-1"})),
    ):
        wf_resp = client.post(
            "/api/v1/workflows/order-to-procurement",
            headers=h_apex,
            json={
                "sales_order_id": so["id"],
                "inventory_connection_id": conn["id"],
                "procurement_connection_id": conn["id"],
                "product_id": prod["id"],
                "location_id": loc["id"],
                "vendor_id": vendor["id"],
                "requested_quantity": "5",
            },
        )
    assert wf_resp.status_code in (200, 201), wf_resp.text
    wf_id = wf_resp.json()["id"]
    assert wf_resp.json()["status"] == "awaiting_approval"
    # Notification sent ONLY through Apex's bot token, never Northstar's
    assert any("222222:APEX_BOT_TOKEN_9999" in u for u in sent_calls)
    assert not any("333333:NORTH_BOT_TOKEN_8888" in u for u in sent_calls)

    # Invalid webhook secret rejected (401)
    bad_wh = client.post(
        f"/api/v1/telegram/webhook/{apex_int_id}",
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong-secret"},
        json={"update_id": 100, "callback_query": {"id": "cb-bad", "from": {"id": 901}, "data": f"wf_approve:{wf_id}"}},
    )
    assert bad_wh.status_code == 401

    # Link Apex admin's Telegram account via /link <code>
    link_code = client.post("/api/v1/telegram/account-link", headers=h_apex).json()["verification_code"]
    with patch("app.modules.telegram.service.httpx.Client", _mock_tg_httpx(post_fn=_capture_post)):
        link_wh = client.post(
            f"/api/v1/telegram/webhook/{apex_int_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": apex_secret},
            json={
                "update_id": 101,
                "message": {"chat": {"id": 9001, "type": "private"}, "from": {"id": 9001, "username": "apex_tg"}, "text": f"/link {link_code}"},
            },
        )
    assert link_wh.status_code == 200
    assert link_wh.json()["handled"] == "account_linked"

    # Cross-tenant callback attack: Northstar bot tries to approve Apex workflow -> 404 NotFoundError
    north_link_code = client.post("/api/v1/telegram/account-link", headers=h_north).json()["verification_code"]
    with patch("app.modules.telegram.service.httpx.Client", _mock_tg_httpx(post_fn=_capture_post)):
        client.post(
            f"/api/v1/telegram/webhook/{north_int_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": north_secret},
            json={
                "update_id": 102,
                "message": {"chat": {"id": 9002, "type": "private"}, "from": {"id": 9002, "username": "north_tg"}, "text": f"/link {north_link_code}"},
            },
        )
        cross_cb = client.post(
            f"/api/v1/telegram/webhook/{north_int_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": north_secret},
            json={
                "update_id": 103,
                "callback_query": {"id": "cb-cross", "from": {"id": 9002, "username": "north_tg"}, "data": f"wf_approve:{wf_id}"},
            },
        )
    assert cross_cb.status_code == 404

    # Authorized approval through Apex's bot executes workflow transition!
    with (
        patch("app.modules.telegram.service.httpx.Client", _mock_tg_httpx(post_fn=_capture_post)),
        patch("app.modules.workflow_engine.service.execute_connection_request", return_value=MagicMock(data={"ext_id": "PO-EXT-1"})),
    ):
        ok_cb = client.post(
            f"/api/v1/telegram/webhook/{apex_int_id}",
            headers={"X-Telegram-Bot-Api-Secret-Token": apex_secret},
            json={
                "update_id": 104,
                "callback_query": {"id": "cb-apex-1", "from": {"id": 9001, "username": "apex_tg"}, "data": f"wf_approve:{wf_id}"},
            },
        )
    assert ok_cb.status_code == 200, ok_cb.text
    assert ok_cb.json()["handled"] == "workflow_decision"
    assert ok_cb.json()["decision"] == "approve"

    # Duplicate callback idempotency
    dup_cb = client.post(
        f"/api/v1/telegram/webhook/{apex_int_id}",
        headers={"X-Telegram-Bot-Api-Secret-Token": apex_secret},
        json={
            "update_id": 104,
            "callback_query": {"id": "cb-apex-1", "from": {"id": 9001, "username": "apex_tg"}, "data": f"wf_approve:{wf_id}"},
        },
    )
    assert dup_cb.status_code == 200
    assert dup_cb.json()["handled"] == "duplicate_callback"

    # Verify AuditEvent recorded
    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        audits = db.execute(
            select(AuditEvent).where(
                AuditEvent.organization_id == uuid.UUID(prod["organization_id"]),
                AuditEvent.operation == "telegram.workflow.approved",
            )
        ).scalars().all()
        assert len(audits) == 1


def test_byob_all_six_notification_categories_and_webhook_lifecycle(client: TestClient, monkeypatch):
    monkeypatch.setenv("RCH_PUBLIC_BASE_URL", "https://rch.demo.example.com")
    from app.core.config import get_settings

    get_settings.cache_clear()

    tenant = register_tenant(client, org_name="Lifecycle Org", email="life_admin@example.com")
    headers = auth_headers(tenant["access_token"])

    api_calls: list[tuple[str, dict]] = []

    def _fake_post(url, *args, **kwargs):
        method = str(url).rsplit("/", 1)[-1]
        api_calls.append((method, kwargs.get("json") or {}))
        r = MagicMock(status_code=200)
        if method == "getChat":
            r.json.return_value = {"ok": True, "result": {"id": -100777, "type": "group", "title": "Life Group"}}
        elif method == "getUpdates":
            r.json.return_value = {"ok": True, "result": []}
        else:
            r.json.return_value = {"ok": True, "result": True}
        return r

    get_me_resp = MagicMock(status_code=200)
    get_me_resp.json.return_value = {
        "ok": True,
        "result": {"id": 444444, "is_bot": True, "first_name": "life_bot", "username": "life_bot"},
    }

    with (
        patch("app.modules.telegram.service.httpx.Client", _mock_tg_httpx(get_resp=get_me_resp, post_fn=_fake_post)),
    ):
        # 1. Connect bot -> registers setWebhook with per-integration URL & secret
        bot_resp = client.post(
            "/api/v1/telegram/bot/connect",
            headers=headers,
            json={"bot_token": "444444:LIFE_TOKEN_1111"},
        )
        assert bot_resp.status_code == 200
        int_id = bot_resp.json()["id"]
        assert any(
            m == "setWebhook" and p.get("url") == f"https://rch.demo.example.com/api/v1/telegram/webhook/{int_id}"
            for m, p in api_calls
        )

        # 2. Chat discovery -> deleteWebhook -> getUpdates -> setWebhook
        api_calls.clear()
        client.post("/api/v1/telegram/chat/discover", headers=headers)
        methods = [m for m, _ in api_calls]
        assert methods == ["deleteWebhook", "getUpdates", "setWebhook"]

        # 3. Connect chat & enable
        client.post("/api/v1/telegram/chat/connect", headers=headers, json={"chat_id": "-100777"})
        client.put("/api/v1/telegram/preferences", headers=headers, json={"is_enabled": True})

        # 4. Token rotation -> re-registers setWebhook with new secret
        api_calls.clear()
        rot_resp = client.post(
            "/api/v1/telegram/bot/connect",
            headers=headers,
            json={"bot_token": "444444:LIFE_TOKEN_2222"},
        )
        assert rot_resp.status_code == 200
        assert any(m == "setWebhook" for m, _ in api_calls)

        # 5. Verify all 6 categories fire & respect preferences
        SessionLocal = get_session_factory()
        with SessionLocal() as db:
            org_id = uuid.UUID(bot_resp.json()["organization_id"])
            from app.modules.telegram.models import TelegramUserLink
            from app.core.database import utcnow

            user_id = uuid.UUID(tenant["user"]["id"])
            now = utcnow()
            db.add(TelegramUserLink(
                organization_id=org_id, user_id=user_id, telegram_user_id="89001",
                verification_code="assigned-fixture", expires_at=now, verified_at=now, is_active=True,
            ))
            db.commit()
            api_calls.clear()
            assert notify_tenant_event(
                db, organization_id=org_id, category="procurement_approval",
                title="Assigned approval", message="Proposal requires review", recipient_user_id=user_id,
            )
            assert [(m, payload.get("chat_id")) for m, payload in api_calls] == [("sendMessage", "89001")]
            api_calls.clear()
            assert not notify_tenant_event(
                db, organization_id=org_id, category="procurement_approval",
                title="Assigned approval", message="Proposal requires review", recipient_user_id=uuid.uuid4(),
            )
            assert not api_calls

            for cat in (
                "connection_events",
                "sync_events",
                "inventory_shortage",
                "procurement_approval",
                "workflow_conflict",
                "workflow_completed",
            ):
                api_calls.clear()
                sent = notify_tenant_event(db, organization_id=org_id, category=cat, title=cat, message="msg")
                assert sent is True
                assert any(m == "sendMessage" for m, _ in api_calls)

            # Disable sync_events -> must NOT send
            client.put(
                "/api/v1/telegram/preferences",
                headers=headers,
                json={"notification_preferences": {"sync_events": False}},
            )
            db.expire_all()
            api_calls.clear()
            sent_disabled = notify_tenant_event(
                db, organization_id=org_id, category="sync_events", title="sync", message="msg"
            )
            assert sent_disabled is False
            assert not any(m == "sendMessage" for m, _ in api_calls)

        # 6. Disconnect -> calls deleteWebhook
        api_calls.clear()
        client.post("/api/v1/telegram/bot/disconnect", headers=headers)
        assert any(m == "deleteWebhook" for m, _ in api_calls)

    get_settings.cache_clear()
