"""Phase 5D.1 identity ambiguity persistence table and constraints.

Revision ID: 0012_phase5d_identity_ambiguity
Revises: 0011_phase5c_canonical_expansion
Create Date: 2026-11-28
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012_phase5d_identity_ambiguity"
down_revision: str = "0011_phase5c_canonical_expansion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "identity_ambiguities",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("connection_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("canonical_entity_type", sa.String(length=64), nullable=False),
        sa.Column("external_resource", sa.String(length=120), nullable=False),
        sa.Column("external_record_id", sa.String(length=256), nullable=False),
        sa.Column(
            "candidate_entity_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "incoming_payload_summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("match_reason", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default=sa.text("'open'")),
        sa.Column("resolved_canonical_entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("resolved_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["connection_id"], ["integration_connections.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["resolved_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('open', 'linked', 'created_new', 'dismissed')",
            name="ck_identity_ambiguities_status",
        ),
        sa.CheckConstraint(
            "canonical_entity_type IN ("
            "'customer', 'contact', 'product', 'vendor', "
            "'inventory_location', 'inventory_balance', 'sales_order', "
            "'purchase_order_reference', 'purchase_order_line', "
            "'goods_receipt', 'goods_receipt_line'"
            ")",
            name="ck_identity_ambiguities_entity_type",
        ),
    )

    op.create_index(
        "ix_identity_ambiguities_organization_id",
        "identity_ambiguities",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_identity_ambiguities_connection_id",
        "identity_ambiguities",
        ["connection_id"],
        unique=False,
    )
    op.create_index(
        "ix_identity_ambiguities_org_status",
        "identity_ambiguities",
        ["organization_id", "status"],
        unique=False,
    )
    op.create_index(
        "uq_identity_ambiguity_open_record",
        "identity_ambiguities",
        ["organization_id", "connection_id", "external_resource", "external_record_id"],
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_identity_ambiguity_open_record",
        table_name="identity_ambiguities",
        postgresql_where=sa.text("status = 'open'"),
    )
    op.drop_index("ix_identity_ambiguities_org_status", table_name="identity_ambiguities")
    op.drop_index("ix_identity_ambiguities_connection_id", table_name="identity_ambiguities")
    op.drop_index("ix_identity_ambiguities_organization_id", table_name="identity_ambiguities")
    op.drop_table("identity_ambiguities")
