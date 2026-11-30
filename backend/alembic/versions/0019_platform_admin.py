"""Add is_platform_admin flag to users for separate platform-level authorization.

Revision ID: 0019_platform_admin
Revises: 0018_telegram_byob
Create Date: 2026-11-29
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0019_platform_admin"
down_revision = "0018_telegram_byob"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "is_platform_admin",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "is_platform_admin")
