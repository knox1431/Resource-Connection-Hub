"""Module 1: connector_manifests versioned capability table

Revision ID: 0002_module1_connector_registry
Revises: 0001_phase0_identity_audit
Create Date: 2026-11-28
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0002_module1_connector_registry"
down_revision: Union[str, None] = "0001_phase0_identity_audit"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "connector_manifests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("connector_key", sa.String(length=120), nullable=False),
        sa.Column("provider_name", sa.String(length=200), nullable=False),
        sa.Column("product_name", sa.String(length=200), nullable=False),
        sa.Column("product_version", sa.String(length=64), nullable=False),
        sa.Column("connector_version", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("is_test_provider", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("auth_methods", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("supported_resources", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("supported_operations", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("read_write_capabilities", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("pagination_capabilities", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("webhook_capabilities", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("polling_capabilities", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("rate_limit_behavior", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("known_restrictions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("manifest_checksum", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "organization_id",
            "connector_key",
            "connector_version",
            name="uq_connector_manifest_org_key_ver",
        ),
    )
    op.create_index("ix_connector_manifests_organization_id", "connector_manifests", ["organization_id"])
    op.create_index(
        "ix_connector_manifests_org_key",
        "connector_manifests",
        ["organization_id", "connector_key"],
    )


def downgrade() -> None:
    op.drop_table("connector_manifests")
