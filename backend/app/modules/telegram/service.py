from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret_dict, encrypt_secret_dict
from app.core.database import utcnow
from app.core.errors import NotFoundError, RCHError


def AuthorizationError(message: str, status_code: int = 403) -> RCHError:
    return RCHError(
        status_code=status_code,
        error_category="authorization_error",
        code="authorization_denied",
        message=message,
    )
from app.core.security import APPROVER_ROLES, TenantContext
from app.core.telemetry import get_correlation_id
from app.modules.audit.service import record_audit_event
from app.modules.identity.models import Membership, Organization, User
from app.modules.telegram.models import (
    DEFAULT_NOTIFICATION_PREFERENCES,
    TelegramCallbackEvent,
    TelegramUserLink,
    TenantTelegramIntegration,
)

TELEGRAM_API_BASE = "https://api.telegram.org"


def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _telegram_api_call(
    bot_token: str,
    method: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout_seconds: float = 10.0,
) -> Any:
    """Call Telegram Bot API without ever leaking the bot_token in exceptions or logs."""
    url = f"{TELEGRAM_API_BASE}/bot{bot_token}/{method}"
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout_seconds), follow_redirects=False) as client:
            if payload is not None:
                resp = client.post(url, json=payload)
            else:
                resp = client.get(url)
    except httpx.TimeoutException:
        raise RCHError(
            status_code=504,
            error_category="timeout",
            code="telegram_timeout",
            message=f"Telegram API request ({method}) timed out.",
        ) from None
    except httpx.HTTPError as exc:
        raise RCHError(
            status_code=502,
            error_category="network_error",
            code="telegram_network_error",
            message=f"Network error contacting Telegram API ({method}): {type(exc).__name__}",
        ) from None

    try:
        data = resp.json()
    except ValueError:
        raise RCHError(
            status_code=502,
            error_category="malformed_response",
            code="telegram_invalid_response",
            message="Telegram API returned an invalid response.",
        ) from None

    if resp.status_code == 401 or (isinstance(data, dict) and data.get("error_code") == 401):
        raise RCHError(
            status_code=400,
            error_category="authentication_error",
            code="telegram_invalid_token",
            message="Telegram rejected the provided bot token. Verify the token from @BotFather.",
        )

    if resp.status_code >= 400 or not isinstance(data, dict) or not data.get("ok"):
        desc = str(data.get("description", "")) if isinstance(data, dict) else f"HTTP {resp.status_code}"
        desc = desc.replace(bot_token, "[REDACTED]")
        raise RCHError(
            status_code=502,
            error_category="upstream_client_error",
            code="telegram_api_error",
            message=f"Telegram API error ({method}): {desc}",
        )
    return data.get("result")


def _decrypt_bot_credentials(integration: TenantTelegramIntegration) -> tuple[str, str | None]:
    if not integration.encrypted_bot_token:
        raise RCHError(
            status_code=400,
            error_category="configuration_error",
            code="telegram_bot_not_configured",
            message="No Telegram bot is connected for this tenant.",
        )
    secret = decrypt_secret_dict(
        integration.encrypted_bot_token,
        key_version=integration.encryption_key_version,
    )
    token = str(secret.get("bot_token") or "").strip()
    if not token:
        raise RCHError(
            status_code=400,
            error_category="configuration_error",
            code="telegram_bot_not_configured",
            message="No Telegram bot is connected for this tenant.",
        )
    wh_secret = str(secret.get("webhook_secret") or "").strip() or None
    return token, wh_secret


def _decrypt_bot_token(integration: TenantTelegramIntegration) -> str:
    token, _ = _decrypt_bot_credentials(integration)
    return token


def _register_webhook_if_public(
    bot_token: str,
    integration_id: uuid.UUID,
    webhook_secret: str | None,
) -> bool:
    from app.core.config import get_settings

    base = (get_settings().rch_public_base_url or "").strip().rstrip("/")
    if not base.startswith("https://") or not webhook_secret:
        return False
    webhook_url = f"{base}/api/v1/telegram/webhook/{integration_id}"
    _telegram_api_call(
        bot_token,
        "setWebhook",
        {
            "url": webhook_url,
            "secret_token": webhook_secret,
            "allowed_updates": ["message", "callback_query"],
        },
        timeout_seconds=10.0,
    )
    return True


def _to_integration_response(
    integration: TenantTelegramIntegration | None,
    organization_id: uuid.UUID,
    *,
    webhook_secret_once: str | None = None,
) -> dict[str, Any]:
    if integration is None:
        return {
            "id": None,
            "organization_id": organization_id,
            "configured": False,
            "has_bot_token": False,
            "token_masked": None,
            "bot_id": None,
            "bot_username": None,
            "bot_first_name": None,
            "chat_id": None,
            "chat_type": None,
            "chat_title": None,
            "chat_verification_code": None,
            "chat_verified_at": None,
            "status": "not_configured",
            "is_enabled": False,
            "notification_preferences": dict(DEFAULT_NOTIFICATION_PREFERENCES),
            "last_successful_notification_at": None,
            "last_error": None,
            "webhook_url": None,
            "webhook_secret_once": None,
            "updated_at": None,
        }
    has_token = bool(integration.encrypted_bot_token)
    return {
        "id": integration.id,
        "organization_id": integration.organization_id,
        "configured": has_token and integration.status != "disconnected",
        "has_bot_token": has_token,
        "token_masked": f"••••{integration.token_last4}" if has_token and integration.token_last4 else None,
        "bot_id": integration.bot_id,
        "bot_username": integration.bot_username,
        "bot_first_name": integration.bot_first_name,
        "chat_id": integration.chat_id,
        "chat_type": integration.chat_type,
        "chat_title": integration.chat_title,
        "chat_verification_code": integration.chat_verification_code,
        "chat_verified_at": integration.chat_verified_at,
        "status": integration.status,
        "is_enabled": integration.is_enabled,
        "notification_preferences": dict(
            integration.notification_preferences or DEFAULT_NOTIFICATION_PREFERENCES
        ),
        "last_successful_notification_at": integration.last_successful_notification_at,
        "last_error": integration.last_error,
        "webhook_url": f"/api/v1/telegram/webhook/{integration.id}",
        "webhook_secret_once": webhook_secret_once,
        "updated_at": integration.updated_at,
    }


def get_tenant_integration(db: Session, ctx: TenantContext) -> dict[str, Any]:
    row = db.execute(
        select(TenantTelegramIntegration).where(
            TenantTelegramIntegration.organization_id == ctx.organization_id
        )
    ).scalar_one_or_none()
    return _to_integration_response(row, ctx.organization_id)


def connect_tenant_bot(
    db: Session,
    ctx: TenantContext,
    bot_token: str,
) -> dict[str, Any]:
    clean_token = bot_token.strip()
    bot_info = _telegram_api_call(clean_token, "getMe")
    if not isinstance(bot_info, dict) or not bot_info.get("id"):
        raise RCHError(
            status_code=400,
            error_category="authentication_error",
            code="telegram_invalid_bot_identity",
            message="Telegram getMe did not return a valid bot identity.",
        )

    raw_webhook_secret = secrets.token_urlsafe(24)
    key_ver, ciphertext = encrypt_secret_dict(
        {"bot_token": clean_token, "webhook_secret": raw_webhook_secret}
    )
    webhook_hash = _hash_secret(raw_webhook_secret)
    chat_verify_code = f"RCH-{secrets.token_hex(3).upper()}"
    token_last4 = clean_token[-4:] if len(clean_token) >= 4 else "****"

    row = db.execute(
        select(TenantTelegramIntegration).where(
            TenantTelegramIntegration.organization_id == ctx.organization_id
        )
    ).scalar_one_or_none()

    if row is None:
        row = TenantTelegramIntegration(
            organization_id=ctx.organization_id,
            encrypted_bot_token=ciphertext,
            encryption_key_version=key_ver,
            token_last4=token_last4,
            bot_id=str(bot_info["id"]),
            bot_username=bot_info.get("username"),
            bot_first_name=bot_info.get("first_name"),
            webhook_secret_hash=webhook_hash,
            chat_verification_code=chat_verify_code,
            status="bot_verified",
            is_enabled=False,
            notification_preferences=dict(DEFAULT_NOTIFICATION_PREFERENCES),
            created_by_user_id=ctx.user_id,
        )
        db.add(row)
    else:
        row.encrypted_bot_token = ciphertext
        row.encryption_key_version = key_ver
        row.token_last4 = token_last4
        row.bot_id = str(bot_info["id"])
        row.bot_username = bot_info.get("username")
        row.bot_first_name = bot_info.get("first_name")
        row.webhook_secret_hash = webhook_hash
        if not row.chat_verification_code:
            row.chat_verification_code = chat_verify_code
        row.status = "active" if (row.chat_id and row.is_enabled) else (
            "chat_connected" if row.chat_id else "bot_verified"
        )
        row.last_error = None

    db.flush()
    _register_webhook_if_public(clean_token, row.id, raw_webhook_secret)
    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        operation="telegram.bot.connected",
        result="success",
        message=f"Connected tenant Telegram bot @{row.bot_username or row.bot_id}.",
        details={"bot_id": row.bot_id, "bot_username": row.bot_username},
    )
    db.commit()
    db.refresh(row)
    return _to_integration_response(row, ctx.organization_id, webhook_secret_once=raw_webhook_secret)


def discover_tenant_chats(db: Session, ctx: TenantContext) -> list[dict[str, Any]]:
    row = db.execute(
        select(TenantTelegramIntegration).where(
            TenantTelegramIntegration.organization_id == ctx.organization_id
        )
    ).scalar_one_or_none()
    if row is None or not row.encrypted_bot_token:
        raise RCHError(
            status_code=400,
            error_category="configuration_error",
            code="telegram_bot_not_configured",
            message="Connect a Telegram bot token first before discovering chats.",
        )

    token, wh_secret = _decrypt_bot_credentials(row)
    # Telegram rejects getUpdates with 409 Conflict if a webhook is active.
    # Temporarily remove webhook, poll getUpdates, then restore webhook if public HTTPS is configured.
    try:
        _telegram_api_call(token, "deleteWebhook", {"drop_pending_updates": False})
    except Exception:
        pass
    try:
        updates = _telegram_api_call(token, "getUpdates", {"limit": 50})
    finally:
        try:
            _register_webhook_if_public(token, row.id, wh_secret)
        except Exception:
            pass
    discovered: dict[str, dict[str, Any]] = {}
    if isinstance(updates, list):
        for upd in updates:
            if not isinstance(upd, dict):
                continue
            msg = upd.get("message") or upd.get("my_chat_member") or upd.get("channel_post")
            if not isinstance(msg, dict):
                continue
            chat = msg.get("chat")
            if not isinstance(chat, dict) or chat.get("id") is None:
                continue
            cid = str(chat["id"])
            text = str(msg.get("text") or "")
            matched_code = bool(row.chat_verification_code and row.chat_verification_code in text)
            title = (
                chat.get("title")
                or " ".join(p for p in (chat.get("first_name"), chat.get("last_name")) if p)
                or chat.get("username")
                or f"Chat {cid}"
            )
            existing = discovered.get(cid)
            discovered[cid] = {
                "chat_id": cid,
                "chat_type": str(chat.get("type") or "private"),
                "title": str(title),
                "username": chat.get("username"),
                "matched_verification_code": matched_code or (existing["matched_verification_code"] if existing else False),
            }
    return list(discovered.values())


def connect_tenant_chat(
    db: Session,
    ctx: TenantContext,
    *,
    chat_id: str,
    chat_type: str | None = None,
    chat_title: str | None = None,
) -> dict[str, Any]:
    row = db.execute(
        select(TenantTelegramIntegration).where(
            TenantTelegramIntegration.organization_id == ctx.organization_id
        )
    ).scalar_one_or_none()
    if row is None or not row.encrypted_bot_token:
        raise RCHError(
            status_code=400,
            error_category="configuration_error",
            code="telegram_bot_not_configured",
            message="Connect a Telegram bot token first before connecting a chat.",
        )

    token = _decrypt_bot_token(row)
    chat_info = _telegram_api_call(token, "getChat", {"chat_id": chat_id.strip()})
    if not isinstance(chat_info, dict):
        chat_info = {}

    resolved_type = str(chat_info.get("type") or chat_type or "private")
    resolved_title = str(
        chat_info.get("title")
        or " ".join(p for p in (chat_info.get("first_name"), chat_info.get("last_name")) if p)
        or chat_info.get("username")
        or chat_title
        or f"Chat {chat_id}"
    )

    row.chat_id = chat_id.strip()
    row.chat_type = resolved_type
    row.chat_title = resolved_title
    row.chat_verified_at = utcnow()
    row.status = "active" if row.is_enabled else "chat_connected"
    row.last_error = None
    db.flush()

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        operation="telegram.chat.connected",
        result="success",
        message=f"Connected Telegram {resolved_type} chat '{resolved_title}' ({row.chat_id}).",
        details={"chat_id": row.chat_id, "chat_type": resolved_type},
    )
    db.commit()
    db.refresh(row)
    return _to_integration_response(row, ctx.organization_id)


def send_test_notification(db: Session, ctx: TenantContext) -> dict[str, Any]:
    row = db.execute(
        select(TenantTelegramIntegration).where(
            TenantTelegramIntegration.organization_id == ctx.organization_id
        )
    ).scalar_one_or_none()
    if row is None or not row.encrypted_bot_token:
        raise RCHError(
            status_code=400,
            error_category="configuration_error",
            code="telegram_bot_not_configured",
            message="Connect a Telegram bot token first.",
        )
    if not row.chat_id:
        raise RCHError(
            status_code=400,
            error_category="configuration_error",
            code="telegram_chat_not_connected",
            message="Connect a destination Telegram chat first.",
        )

    token = _decrypt_bot_token(row)
    org = db.get(Organization, ctx.organization_id)
    org_name = org.name if org is not None else str(ctx.organization_id)
    text = (
        f"RCH Test Notification\n"
        f"Tenant: {org_name}\n"
        f"Bot: @{row.bot_username or row.bot_id}\n"
        f"Status: Connected and verified."
    )
    try:
        _telegram_api_call(token, "sendMessage", {"chat_id": row.chat_id, "text": text})
    except RCHError as exc:
        row.last_error = exc.message
        db.commit()
        raise

    now = utcnow()
    row.last_successful_notification_at = now
    row.last_error = None
    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        operation="telegram.notification.test",
        result="success",
        message=f"Sent test Telegram notification to chat {row.chat_id}.",
    )
    db.commit()
    return {
        "delivered": True,
        "message": f"Test notification delivered to {row.chat_title or row.chat_id}.",
        "chat_id": row.chat_id,
        "sent_at": now,
    }


def update_preferences(
    db: Session,
    ctx: TenantContext,
    *,
    is_enabled: bool | None,
    notification_preferences: dict[str, bool] | None,
) -> dict[str, Any]:
    row = db.execute(
        select(TenantTelegramIntegration).where(
            TenantTelegramIntegration.organization_id == ctx.organization_id
        )
    ).scalar_one_or_none()
    if row is None or not row.encrypted_bot_token:
        raise RCHError(
            status_code=400,
            error_category="configuration_error",
            code="telegram_bot_not_configured",
            message="Connect a Telegram bot before configuring preferences.",
        )

    if is_enabled is True and not row.chat_id:
        raise RCHError(
            status_code=400,
            error_category="configuration_error",
            code="telegram_chat_not_connected",
            message="Connect and verify a destination chat before enabling the integration.",
        )

    if notification_preferences is not None:
        merged = dict(DEFAULT_NOTIFICATION_PREFERENCES)
        merged.update(row.notification_preferences or {})
        merged.update(notification_preferences)
        row.notification_preferences = merged

    if is_enabled is not None:
        row.is_enabled = is_enabled
        row.status = "active" if is_enabled else ("chat_connected" if row.chat_id else "bot_verified")

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        operation="telegram.preferences.updated",
        result="success",
        message=f"Updated Telegram integration (enabled={row.is_enabled}).",
        details={"is_enabled": row.is_enabled, "preferences": row.notification_preferences},
    )
    db.commit()
    db.refresh(row)
    return _to_integration_response(row, ctx.organization_id)


def disconnect_tenant_bot(db: Session, ctx: TenantContext) -> dict[str, Any]:
    row = db.execute(
        select(TenantTelegramIntegration).where(
            TenantTelegramIntegration.organization_id == ctx.organization_id
        )
    ).scalar_one_or_none()
    if row is None:
        return _to_integration_response(None, ctx.organization_id)

    if row.encrypted_bot_token:
        try:
            token = _decrypt_bot_token(row)
            _telegram_api_call(token, "deleteWebhook", {"drop_pending_updates": False})
        except Exception:
            pass

    prev_bot = row.bot_username or row.bot_id
    row.encrypted_bot_token = None
    row.encryption_key_version = None
    row.token_last4 = None
    row.bot_id = None
    row.bot_username = None
    row.bot_first_name = None
    row.chat_id = None
    row.chat_type = None
    row.chat_title = None
    row.chat_verified_at = None
    row.is_enabled = False
    row.status = "disconnected"
    row.last_error = None
    row.webhook_secret_hash = _hash_secret(secrets.token_urlsafe(24))

    record_audit_event(
        db,
        organization_id=ctx.organization_id,
        actor_user_id=ctx.user_id,
        operation="telegram.bot.disconnected",
        result="success",
        message=f"Disconnected Telegram bot '{prev_bot or 'unknown'}'.",
    )
    db.commit()
    db.refresh(row)
    return _to_integration_response(row, ctx.organization_id)


def generate_account_link_code(db: Session, ctx: TenantContext) -> dict[str, Any]:
    integration = db.execute(
        select(TenantTelegramIntegration).where(
            TenantTelegramIntegration.organization_id == ctx.organization_id
        )
    ).scalar_one_or_none()
    bot_username = integration.bot_username if integration else None

    existing = db.execute(
        select(TelegramUserLink).where(
            TelegramUserLink.organization_id == ctx.organization_id,
            TelegramUserLink.user_id == ctx.user_id,
            TelegramUserLink.is_active.is_(True),
        )
    ).scalar_one_or_none()

    code = f"LINK-{secrets.token_hex(4).upper()}"
    expires_at = utcnow() + timedelta(minutes=15)

    if existing is None:
        existing = TelegramUserLink(
            organization_id=ctx.organization_id,
            user_id=ctx.user_id,
            verification_code=code,
            expires_at=expires_at,
            is_active=True,
        )
        db.add(existing)
    else:
        existing.verification_code = code
        existing.expires_at = expires_at
        existing.verified_at = None
        existing.telegram_user_id = None
        existing.telegram_username = None

    db.commit()
    db.refresh(existing)
    return {
        "linked": False,
        "verification_code": existing.verification_code,
        "expires_at": existing.expires_at,
        "telegram_user_id": None,
        "telegram_username": None,
        "verified_at": None,
        "bot_username": bot_username,
    }


def get_account_link_status(db: Session, ctx: TenantContext) -> dict[str, Any]:
    integration = db.execute(
        select(TenantTelegramIntegration).where(
            TenantTelegramIntegration.organization_id == ctx.organization_id
        )
    ).scalar_one_or_none()
    link = db.execute(
        select(TelegramUserLink).where(
            TelegramUserLink.organization_id == ctx.organization_id,
            TelegramUserLink.user_id == ctx.user_id,
            TelegramUserLink.is_active.is_(True),
        )
    ).scalar_one_or_none()
    if link is None:
        return {
            "linked": False,
            "bot_username": integration.bot_username if integration else None,
        }
    return {
        "linked": bool(link.verified_at and link.telegram_user_id),
        "verification_code": None if link.verified_at else link.verification_code,
        "expires_at": None if link.verified_at else link.expires_at,
        "telegram_user_id": link.telegram_user_id,
        "telegram_username": link.telegram_username,
        "verified_at": link.verified_at,
        "bot_username": integration.bot_username if integration else None,
    }


def _complete_link_code_for_tenant(
    db: Session,
    *,
    organization_id: uuid.UUID,
    code: str,
    tg_user_id: str,
    tg_username: str | None,
) -> TelegramUserLink | None:
    now = utcnow()
    link = db.execute(
        select(TelegramUserLink).where(
            TelegramUserLink.organization_id == organization_id,
            TelegramUserLink.verification_code == code.strip(),
            TelegramUserLink.is_active.is_(True),
            TelegramUserLink.expires_at >= now,
        )
    ).scalar_one_or_none()
    if link is None:
        return None
    link.telegram_user_id = tg_user_id
    link.telegram_username = tg_username
    link.verified_at = now
    db.flush()
    record_audit_event(
        db,
        organization_id=organization_id,
        actor_user_id=link.user_id,
        operation="telegram.account.linked",
        result="success",
        message=f"Linked Telegram user @{tg_username or tg_user_id} to RCH user.",
        details={"telegram_user_id": tg_user_id},
    )
    return link


def notify_tenant_event(
    db: Session,
    *,
    organization_id: uuid.UUID,
    category: str,
    title: str,
    message: str,
    inline_buttons: list[list[dict[str, str]]] | None = None,
    recipient_user_id: uuid.UUID | None = None,
) -> bool:
    """Send a notification strictly through the tenant's own configured bot. Never falls back globally."""
    integration = db.execute(
        select(TenantTelegramIntegration).where(
            TenantTelegramIntegration.organization_id == organization_id
        )
    ).scalar_one_or_none()
    if (
        integration is None
        or not integration.is_enabled
        or not integration.encrypted_bot_token
    ):
        return False

    prefs = integration.notification_preferences or DEFAULT_NOTIFICATION_PREFERENCES
    if prefs.get(category, True) is False:
        return False

    chat_id = integration.chat_id
    if recipient_user_id is not None:
        chat_id = db.scalar(
            select(TelegramUserLink.telegram_user_id).where(
                TelegramUserLink.organization_id == organization_id,
                TelegramUserLink.user_id == recipient_user_id,
                TelegramUserLink.is_active.is_(True),
                TelegramUserLink.verified_at.is_not(None),
                TelegramUserLink.telegram_user_id.is_not(None),
            ).order_by(TelegramUserLink.verified_at.desc()).limit(1)
        )
    if not chat_id:
        return False

    try:
        token = _decrypt_bot_token(integration)
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": f"{title}\n\n{message}",
        }
        if inline_buttons:
            payload["reply_markup"] = {"inline_keyboard": inline_buttons}
        _telegram_api_call(token, "sendMessage", payload, timeout_seconds=5.0)
        integration.last_successful_notification_at = utcnow()
        integration.last_error = None
        return True
    except Exception as exc:
        integration.last_error = str(exc)[:300]
        return False


def process_telegram_webhook(
    db: Session,
    *,
    integration_id: uuid.UUID,
    secret_header: str | None,
    update: dict[str, Any],
) -> dict[str, Any]:
    integration = db.get(TenantTelegramIntegration, integration_id)
    if integration is None or integration.status == "disconnected" or not integration.encrypted_bot_token:
        raise RCHError(
            status_code=403,
            error_category="authorization_error",
            code="telegram_integration_unavailable",
            message="Telegram integration is unknown, disabled, or disconnected.",
        )

    if not secret_header or not hmac.compare_digest(
        _hash_secret(secret_header), integration.webhook_secret_hash
    ):
        record_audit_event(
            db,
            organization_id=integration.organization_id,
            operation="telegram.webhook.rejected",
            result="failure",
            error_category="authentication_error",
            message="Rejected Telegram webhook with invalid secret token.",
        )
        db.commit()
        raise AuthorizationError("Invalid Telegram webhook secret.", status_code=401)

    update_id = str(update.get("update_id") or "")
    token = _decrypt_bot_token(integration)

    # 1. Handle text commands (/start <code>, /link <code>, /verify <code>)
    msg = update.get("message")
    if isinstance(msg, dict):
        text = str(msg.get("text") or "").strip()
        from_user = msg.get("from") or {}
        tg_user_id = str(from_user.get("id") or "")
        tg_username = from_user.get("username")
        chat_id = str((msg.get("chat") or {}).get("id") or "")

        parts = text.split()
        if len(parts) >= 2 and parts[0].lower() in ("/start", "/link", "/verify"):
            code = parts[1].strip()
            if integration.chat_verification_code and code == integration.chat_verification_code and chat_id:
                integration.chat_id = chat_id
                integration.chat_type = str((msg.get("chat") or {}).get("type") or "private")
                integration.chat_title = str((msg.get("chat") or {}).get("title") or tg_username or f"Chat {chat_id}")
                integration.chat_verified_at = utcnow()
                if integration.status == "bot_verified":
                    integration.status = "chat_connected"
                db.commit()
                try:
                    _telegram_api_call(token, "sendMessage", {"chat_id": chat_id, "text": "RCH destination chat verified."})
                except Exception:
                    pass
                return {"handled": "chat_verified", "chat_id": chat_id}

            if tg_user_id:
                linked = _complete_link_code_for_tenant(
                    db,
                    organization_id=integration.organization_id,
                    code=code,
                    tg_user_id=tg_user_id,
                    tg_username=tg_username,
                )
                db.commit()
                if linked is not None and chat_id:
                    try:
                        _telegram_api_call(
                            token,
                            "sendMessage",
                            {"chat_id": chat_id, "text": "Your Telegram account is now linked to RCH."},
                        )
                    except Exception:
                        pass
                    return {"handled": "account_linked", "user_id": str(linked.user_id)}

        return {"handled": "message_ignored"}

    # 2. Handle inline callback_query (workflow approve/reject)
    cb = update.get("callback_query")
    if not isinstance(cb, dict):
        return {"handled": "ignored"}

    if not integration.is_enabled:
        raise RCHError(
            status_code=403,
            error_category="authorization_error",
            code="telegram_integration_disabled",
            message="Telegram integration is disabled for this tenant.",
        )

    cb_id = str(cb.get("id") or "").strip()
    cb_data = str(cb.get("data") or "").strip()
    from_user = cb.get("from") or {}
    tg_user_id = str(from_user.get("id") or "").strip()
    tg_username = from_user.get("username")

    if not cb_id or not cb_data or not tg_user_id:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="telegram_invalid_callback",
            message="Malformed Telegram callback query.",
        )

    # Duplicate callback idempotency check
    existing_cb = db.execute(
        select(TelegramCallbackEvent).where(
            TelegramCallbackEvent.integration_id == integration.id,
            TelegramCallbackEvent.callback_query_id == cb_id,
        )
    ).scalar_one_or_none()
    if existing_cb is not None:
        return {"handled": "duplicate_callback", "callback_query_id": cb_id}

    # Resolve verified RCH user in THIS tenant only
    link = db.execute(
        select(TelegramUserLink).where(
            TelegramUserLink.organization_id == integration.organization_id,
            TelegramUserLink.telegram_user_id == tg_user_id,
            TelegramUserLink.is_active.is_(True),
            TelegramUserLink.verified_at.is_not(None),
        )
    ).scalar_one_or_none()
    if link is None:
        record_audit_event(
            db,
            organization_id=integration.organization_id,
            operation="telegram.callback.rejected",
            result="failure",
            error_category="authorization_error",
            message=f"Unlinked Telegram user {tg_user_id} attempted callback '{cb_data}'.",
        )
        db.commit()
        raise AuthorizationError("Telegram user is not linked to an active RCH account in this tenant.")

    org = db.get(Organization, integration.organization_id)
    user = db.get(User, link.user_id)
    membership = db.execute(
        select(Membership).where(
            Membership.organization_id == integration.organization_id,
            Membership.user_id == link.user_id,
            Membership.is_active.is_(True),
        )
    ).scalar_one_or_none()
    if org is None or not org.is_active or user is None or not user.is_active or membership is None:
        raise AuthorizationError("RCH user or tenant membership is inactive.")

    if membership.role not in APPROVER_ROLES:
        record_audit_event(
            db,
            organization_id=integration.organization_id,
            actor_user_id=user.id,
            operation="telegram.callback.rejected",
            result="failure",
            error_category="authorization_error",
            message=f"User role '{membership.role}' cannot approve/reject workflows via Telegram.",
        )
        db.commit()
        raise AuthorizationError(f"Role '{membership.role}' is not permitted to approve workflows.")

    if not cb_data.startswith(("wf_approve:", "wf_reject:")):
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="telegram_unsupported_action",
            message=f"Unsupported Telegram callback action '{cb_data}'.",
        )

    action_prefix, exec_id_str = cb_data.split(":", 1)
    decision = "approve" if action_prefix == "wf_approve" else "reject"
    decision_past = "approved" if decision == "approve" else "rejected"
    try:
        execution_id = uuid.UUID(exec_id_str)
    except ValueError as exc:
        raise RCHError(
            status_code=400,
            error_category="validation_error",
            code="telegram_invalid_workflow_id",
            message="Invalid workflow execution ID in Telegram callback.",
        ) from exc

    # Record callback idempotency row before executing
    cb_event = TelegramCallbackEvent(
        integration_id=integration.id,
        organization_id=integration.organization_id,
        update_id=update_id or None,
        callback_query_id=cb_id,
        action_key=cb_data,
        telegram_user_id=tg_user_id,
        status="processed",
    )
    db.add(cb_event)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        return {"handled": "duplicate_callback", "callback_query_id": cb_id}

    ctx = TenantContext(
        user_id=user.id,
        organization_id=integration.organization_id,
        role=membership.role,
        email=user.email,
        correlation_id=get_correlation_id(),
    )
    from app.modules.workflow_engine.schemas import ApproveWorkflowRequest
    from app.modules.workflow_engine.service import approve_or_reject_workflow

    wf_res = approve_or_reject_workflow(
        db,
        ctx,
        execution_id,
        ApproveWorkflowRequest(
            decision=decision,
            comment=f"Decided via Telegram by @{tg_username or tg_user_id}",
        ),
    )

    record_audit_event(
        db,
        organization_id=integration.organization_id,
        actor_user_id=user.id,
        operation=f"telegram.workflow.{decision_past}",
        result="success",
        message=f"Workflow {execution_id} {decision_past} via Telegram by {user.email}.",
        details={"execution_id": str(execution_id), "telegram_user_id": tg_user_id, "workflow_status": wf_res.status},
    )
    db.commit()

    # Best-effort confirmation back via the same tenant's bot
    try:
        _telegram_api_call(
            token,
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": f"Workflow {decision}."},
            timeout_seconds=5.0,
        )
        if integration.chat_id:
            _telegram_api_call(
                token,
                "sendMessage",
                {
                    "chat_id": integration.chat_id,
                    "text": f"Workflow {execution_id} was {decision} by {user.email} (status: {wf_res.status}).",
                },
                timeout_seconds=5.0,
            )
    except Exception:
        pass

    return {
        "handled": "workflow_decision",
        "decision": decision,
        "execution_id": str(execution_id),
        "workflow_status": wf_res.status,
    }
