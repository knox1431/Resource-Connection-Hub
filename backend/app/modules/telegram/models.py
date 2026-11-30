from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TimestampMixin, UUIDPrimaryKeyMixin, utcnow

DEFAULT_NOTIFICATION_PREFERENCES: dict[str, bool] = {
    "connection_events": True,
    "sync_events": True,
    "inventory_shortage": True,
    "procurement_approval": True,
    "workflow_conflict": True,
    "workflow_completed": True,
}


class TenantTelegramIntegration(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "tenant_telegram_integrations"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    encrypted_bot_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    encryption_key_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    token_last4: Mapped[str | None] = mapped_column(String(8), nullable=True)
    bot_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bot_username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    bot_first_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    webhook_secret_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    chat_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    chat_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    chat_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    chat_verification_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    chat_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="disconnected")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    notification_preferences: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=lambda: dict(DEFAULT_NOTIFICATION_PREFERENCES)
    )
    last_successful_notification_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class TelegramUserLink(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "telegram_user_links"
    __table_args__ = (
        UniqueConstraint("organization_id", "telegram_user_id", name="uq_tg_link_org_tg_user"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    telegram_user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    telegram_username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    verification_code: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class TelegramCallbackEvent(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "telegram_callback_events"
    __table_args__ = (
        UniqueConstraint(
            "integration_id", "callback_query_id", name="uq_tg_callback_integration_query"
        ),
    )

    integration_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenant_telegram_integrations.id", ondelete="CASCADE"),
        nullable=False,
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    update_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    callback_query_id: Mapped[str] = mapped_column(String(128), nullable=False)
    action_key: Mapped[str] = mapped_column(String(128), nullable=False)
    telegram_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
