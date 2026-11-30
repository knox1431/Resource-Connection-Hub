"""Add historical_business_events, inventory_snapshots, and deletion_tombstones for Phase 6 ML/analytics readiness.

Revision ID: 0021_historical_data_governance
Revises: 0020_deletion_requests
Create Date: 2026-11-29
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0021_historical_data_governance"
down_revision = "0020_deletion_requests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "historical_business_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("domain", sa.String(length=32), nullable=False),  # sales | product | inventory | procurement
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("canonical_entity_type", sa.String(length=64), nullable=False),
        sa.Column("canonical_entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("location_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("sku", sa.String(length=120), nullable=True),
        sa.Column("source_connection_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("provider_key", sa.String(length=64), nullable=True),
        sa.Column("external_record_id", sa.String(length=255), nullable=True),
        sa.Column("collection_method", sa.String(length=32), nullable=False, server_default="sync"),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("schema_version", sa.String(length=16), nullable=False, server_default="1.0"),
        sa.Column("observation_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_late_event", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("quantity", sa.Numeric(14, 4), nullable=True),
        sa.Column("original_unit", sa.String(length=32), nullable=True),
        sa.Column("normalized_unit", sa.String(length=32), nullable=True),
        sa.Column("unit_price", sa.Numeric(14, 4), nullable=True),
        sa.Column("currency", sa.String(length=16), nullable=True),
        sa.Column("data_quality_status", sa.String(length=24), nullable=False, server_default="valid"),
        sa.Column("quality_issues", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.UniqueConstraint("organization_id", "idempotency_key", name="uq_hist_event_org_idem"),
    )
    op.create_index("ix_hist_events_org_domain_obs", "historical_business_events", ["organization_id", "domain", "observation_at"])
    op.create_index("ix_hist_events_org_prod_obs", "historical_business_events", ["organization_id", "product_id", "observation_at"])

    op.create_table(
        "inventory_snapshots",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("location_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("sku", sa.String(length=120), nullable=True),
        sa.Column("on_hand_qty", sa.Numeric(14, 4), nullable=False),
        sa.Column("reserved_qty", sa.Numeric(14, 4), nullable=False),
        sa.Column("available_qty", sa.Numeric(14, 4), nullable=False),
        sa.Column("incoming_qty", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("damaged_qty", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("blocked_qty", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("original_unit", sa.String(length=32), nullable=True),
        sa.Column("normalized_unit", sa.String(length=32), nullable=True),
        sa.Column("source_connection_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("provider_key", sa.String(length=64), nullable=True),
        sa.Column("external_record_id", sa.String(length=255), nullable=True),
        sa.Column("collection_method", sa.String(length=32), nullable=False, server_default="snapshot"),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("observation_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("data_quality_status", sa.String(length=24), nullable=False, server_default="valid"),
        sa.Column("quality_issues", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.UniqueConstraint("organization_id", "idempotency_key", name="uq_inv_snap_org_idem"),
    )
    op.create_index("ix_inv_snaps_org_prod_loc_obs", "inventory_snapshots", ["organization_id", "product_id", "location_id", "observation_at"])

    op.create_table(
        "deletion_tombstones",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("canonical_entity_type", sa.String(length=64), nullable=False),
        sa.Column("canonical_entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("connection_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("external_record_id", sa.String(length=255), nullable=True),
        sa.Column("ticket_reference", sa.String(length=32), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_del_tombstones_org_ext", "deletion_tombstones", ["organization_id", "external_record_id"])


def downgrade() -> None:
    op.drop_index("ix_del_tombstones_org_ext", table_name="deletion_tombstones")
    op.drop_table("deletion_tombstones")
    op.drop_index("ix_inv_snaps_org_prod_loc_obs", table_name="inventory_snapshots")
    op.drop_table("inventory_snapshots")
    op.drop_index("ix_hist_events_org_prod_obs", table_name="historical_business_events")
    op.drop_index("ix_hist_events_org_domain_obs", table_name="historical_business_events")
    op.drop_table("historical_business_events")
