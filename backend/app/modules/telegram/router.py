from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import ADMIN_ROLES, TenantContext, get_tenant_context, require_roles
from app.modules.telegram import service
from app.modules.telegram.schemas import (
    ConnectTelegramBotRequest,
    ConnectTelegramChatRequest,
    DiscoveredTelegramChat,
    TelegramAccountLinkResponse,
    TelegramIntegrationResponse,
    TelegramTestNotificationResponse,
    UpdateTelegramPreferencesRequest,
)

router = APIRouter(tags=["Telegram BYOB Integration"])


@router.get("/api/v1/telegram/integration", response_model=TelegramIntegrationResponse)
def get_integration(
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.get_tenant_integration(db, ctx)


@router.post("/api/v1/telegram/bot/connect", response_model=TelegramIntegrationResponse)
def connect_bot(
    payload: ConnectTelegramBotRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.connect_tenant_bot(db, ctx, payload.bot_token)


@router.post("/api/v1/telegram/chat/discover", response_model=list[DiscoveredTelegramChat])
def discover_chats(
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    return service.discover_tenant_chats(db, ctx)


@router.post("/api/v1/telegram/chat/connect", response_model=TelegramIntegrationResponse)
def connect_chat(
    payload: ConnectTelegramChatRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.connect_tenant_chat(
        db,
        ctx,
        chat_id=payload.chat_id,
        chat_type=payload.chat_type,
        chat_title=payload.chat_title,
    )


@router.post("/api/v1/telegram/test", response_model=TelegramTestNotificationResponse)
def test_notification(
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.send_test_notification(db, ctx)


@router.put("/api/v1/telegram/preferences", response_model=TelegramIntegrationResponse)
def update_preferences(
    payload: UpdateTelegramPreferencesRequest,
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.update_preferences(
        db,
        ctx,
        is_enabled=payload.is_enabled,
        notification_preferences=(
            payload.notification_preferences.model_dump()
            if payload.notification_preferences is not None
            else None
        ),
    )


@router.post("/api/v1/telegram/bot/disconnect", response_model=TelegramIntegrationResponse)
def disconnect_bot(
    ctx: TenantContext = Depends(require_roles(*ADMIN_ROLES)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.disconnect_tenant_bot(db, ctx)


@router.get("/api/v1/telegram/account-link", response_model=TelegramAccountLinkResponse)
def get_account_link(
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.get_account_link_status(db, ctx)


@router.post("/api/v1/telegram/account-link", response_model=TelegramAccountLinkResponse)
def create_account_link_code(
    ctx: TenantContext = Depends(get_tenant_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return service.generate_account_link_code(db, ctx)


@router.post("/api/v1/telegram/webhook/{integration_id}")
async def telegram_webhook(
    integration_id: uuid.UUID,
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    body = await request.json()
    return service.process_telegram_webhook(
        db,
        integration_id=integration_id,
        secret_header=x_telegram_bot_api_secret_token,
        update=body if isinstance(body, dict) else {},
    )
