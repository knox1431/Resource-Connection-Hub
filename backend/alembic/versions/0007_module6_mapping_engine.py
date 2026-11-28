"""Module 6: field_mappings and field_mapping_history tables

Revision ID: 0007_module6_mapping_engine
Revises: 0006_module5_canonical_gov
Create Date: 2026-11-28
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0007_module6_mapping_engine"
down_revision: Union[str, None] = "0006_module5_canonical_gov"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "field_mappings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("connection_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("integration_connections.id", ondelete="CASCADE"), nullable=False),
        sa.Column("external_resource", sa.String(length=120), nullable=False),
        sa.Column("canonical_entity_type", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("origin", sa.String(length=32), nullable=False, server_default="manual"),
        sa.Column("is_high_impact", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("requires_review", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("reviewed_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rules", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("validation_errors", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("is_valid", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "connection_id",
            "external_resource",
            "canonical_entity_type",
            "version",
            name="uq_field_mapping_conn_res_ent_ver",
        ),
    )
    op.create_index("ix_field_mappings_organization_id", "field_mappings", ["organization_id"])
    op.create_index("ix_field_mapping_org_conn", "field_mappings", ["organization_id", "connection_id"])

    op.create_table(
        "field_mapping_history",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("field_mapping_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("field_mappings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("snapshot_rules", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_field_mapping_history_organization_id", "field_mapping_history", ["organization_id"])
    op.create_index("ix_field_mapping_history_field_mapping_id", "field_mapping_history", ["field_mapping_id"])


def downgrade() -> None:
    op.drop_table("field_mapping_history")
    op.drop_table("field_mappings")
