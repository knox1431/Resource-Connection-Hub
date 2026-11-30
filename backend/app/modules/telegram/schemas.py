from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class ConnectTelegramBotRequest(BaseModel):
    bot_token: str = Field(min_length=20, max_length=256)


class ConnectTelegramChatRequest(BaseModel):
    chat_id: str = Field(min_length=1, max_length=64)
    chat_type: str | None = Field(default=None, max_length=32)
    chat_title: str | None = Field(default=None, max_length=255)


class TelegramNotificationPreferencesPayload(BaseModel):
    connection_events: bool = True
    sync_events: bool = True
    inventory_shortage: bool = True
    procurement_approval: bool = True
    workflow_conflict: bool = True
    workflow_completed: bool = True


class UpdateTelegramPreferencesRequest(BaseModel):
    is_enabled: bool | None = None
    notification_preferences: TelegramNotificationPreferencesPayload | None = None


class DiscoveredTelegramChat(BaseModel):
    chat_id: str
    chat_type: str
    title: str
    username: str | None = None
    matched_verification_code: bool = False


class TelegramIntegrationResponse(BaseModel):
    id: uuid.UUID | None = None
    organization_id: uuid.UUID
    configured: bool
    has_bot_token: bool = False
    token_masked: str | None = None
    bot_id: str | None = None
    bot_username: str | None = None
    bot_first_name: str | None = None
    chat_id: str | None = None
    chat_type: str | None = None
    chat_title: str | None = None
    chat_verification_code: str | None = None
    chat_verified_at: datetime | None = None
    status: str
    is_enabled: bool = False
    notification_preferences: dict[str, bool]
    last_successful_notification_at: datetime | None = None
    last_error: str | None = None
    webhook_url: str | None = None
    webhook_secret_once: str | None = None
    updated_at: datetime | None = None


class TelegramTestNotificationResponse(BaseModel):
    delivered: bool
    message: str
    chat_id: str | None = None
    sent_at: datetime | None = None


class TelegramAccountLinkResponse(BaseModel):
    linked: bool
    verification_code: str | None = None
    expires_at: datetime | None = None
    telegram_user_id: str | None = None
    telegram_username: str | None = None
    verified_at: datetime | None = None
    bot_username: str | None = None
