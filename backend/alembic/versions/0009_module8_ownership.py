"""Module 8: ownership_policies and ownership_conflicts tables

Revision ID: 0009_module8_ownership
Revises: 0008_module7_sync_engine
Create Date: 2026-11-28
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0009_module8_ownership"
down_revision: Union[str, None] = "0008_module7_sync_engine"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ownership_policies",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("field_name", sa.String(length=120), nullable=False, server_default="*"),
        sa.Column("strategy", sa.String(length=32), nullable=False),
        sa.Column("authoritative_connection_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("integration_connections.id", ondelete="SET NULL"), nullable=True),
        sa.Column("priority_connection_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("merge_rule", sa.String(length=64), nullable=True),
        sa.Column("require_reliable_timestamp", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("block_silent_overwrite", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("organization_id", "entity_type", "field_name", name="uq_ownership_org_entity_field"),
    )
    op.create_index("ix_ownership_policies_organization_id", "ownership_policies", ["organization_id"])
    op.create_index("ix_ownership_org_entity", "ownership_policies", ["organization_id", "entity_type"])

    op.create_table(
        "ownership_conflicts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("entity_id", sa.String(length=128), nullable=False),
        sa.Column("field_name", sa.String(length=120), nullable=False),
        sa.Column("existing_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("incoming_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("existing_source_connection_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("incoming_source_connection_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("policy_strategy", sa.String(length=32), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="open"),
        sa.Column("resolution_action", sa.String(length=32), nullable=True),
        sa.Column("resolved_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("resolved_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_ownership_conflicts_organization_id", "ownership_conflicts", ["organization_id"])
    op.create_index("ix_ownership_conflicts_org_status", "ownership_conflicts", ["organization_id", "status"])


def downgrade() -> None:
    op.drop_table("ownership_conflicts")
    op.drop_table("ownership_policies")
