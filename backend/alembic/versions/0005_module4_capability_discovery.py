"""Module 4: discovered_capabilities table

Revision ID: 0005_module4_capability_discovery
Revises: 0004_module3_auth_manager
Create Date: 2026-11-28
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0005_module4_discovery"
down_revision: Union[str, None] = "0004_module3_auth_manager"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "discovered_capabilities",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "connection_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("integration_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("resource_name", sa.String(length=120), nullable=False),
        sa.Column("discovery_source", sa.String(length=32), nullable=False),
        sa.Column("metadata_available", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("endpoint_path", sa.String(length=512), nullable=True),
        sa.Column("fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("relationships", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("supported_operations", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("unsupported_operations", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("supports_read", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("supports_write", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("supports_delete", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("discovered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("connection_id", "resource_name", name="uq_discovered_cap_conn_res"),
    )
    op.create_index("ix_discovered_capabilities_organization_id", "discovered_capabilities", ["organization_id"])
    op.create_index("ix_discovered_capabilities_connection_id", "discovered_capabilities", ["connection_id"])
    op.create_index(
        "ix_discovered_cap_org_conn",
        "discovered_capabilities",
        ["organization_id", "connection_id"],
    )


def downgrade() -> None:
    op.drop_table("discovered_capabilities")
