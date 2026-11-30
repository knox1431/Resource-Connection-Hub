"""Add multi-tenant Bring-Your-Own-Bot (BYOB) Telegram integration tables.

Revision ID: 0018_telegram_byob
Revises: 0017_goods_receipt_accounting
Create Date: 2026-11-29
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0018_telegram_byob"
down_revision = "0017_goods_receipt_accounting"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tenant_telegram_integrations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("encrypted_bot_token", sa.Text(), nullable=True),
        sa.Column("encryption_key_version", sa.String(length=32), nullable=True),
        sa.Column("token_last4", sa.String(length=8), nullable=True),
        sa.Column("bot_id", sa.String(length=64), nullable=True),
        sa.Column("bot_username", sa.String(length=128), nullable=True),
        sa.Column("bot_first_name", sa.String(length=128), nullable=True),
        sa.Column("webhook_secret_hash", sa.String(length=128), nullable=False),
        sa.Column("chat_id", sa.String(length=64), nullable=True),
        sa.Column("chat_type", sa.String(length=32), nullable=True),
        sa.Column("chat_title", sa.String(length=255), nullable=True),
        sa.Column("chat_verification_code", sa.String(length=32), nullable=True),
        sa.Column("chat_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="disconnected"),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("notification_preferences", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("last_successful_notification_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_tenant_telegram_integrations_org",
        "tenant_telegram_integrations",
        ["organization_id"],
    )

    op.create_table(
        "telegram_user_links",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("telegram_user_id", sa.String(length=64), nullable=True),
        sa.Column("telegram_username", sa.String(length=128), nullable=True),
        sa.Column("verification_code", sa.String(length=32), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("organization_id", "telegram_user_id", name="uq_tg_link_org_tg_user"),
    )
    op.create_index("ix_telegram_user_links_code", "telegram_user_links", ["verification_code"])
    op.create_index("ix_telegram_user_links_org_user", "telegram_user_links", ["organization_id", "user_id"])

    op.create_table(
        "telegram_callback_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "integration_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("tenant_telegram_integrations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("update_id", sa.String(length=64), nullable=True),
        sa.Column("callback_query_id", sa.String(length=128), nullable=False),
        sa.Column("action_key", sa.String(length=128), nullable=False),
        sa.Column("telegram_user_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "integration_id", "callback_query_id", name="uq_tg_callback_integration_query"
        ),
    )


def downgrade() -> None:
    op.drop_table("telegram_callback_events")
    op.drop_index("ix_telegram_user_links_org_user", table_name="telegram_user_links")
    op.drop_index("ix_telegram_user_links_code", table_name="telegram_user_links")
    op.drop_table("telegram_user_links")
    op.drop_index("ix_tenant_telegram_integrations_org", table_name="tenant_telegram_integrations")
    op.drop_table("tenant_telegram_integrations")
