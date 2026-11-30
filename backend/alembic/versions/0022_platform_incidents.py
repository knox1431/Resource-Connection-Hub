"""Persist incident review state and mapping dry-run evidence."""

import sqlalchemy as sa
from alembic import op

revision = "0022_platform_incidents"
down_revision = "0021_historical_data_governance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("field_mappings", sa.Column("validated_rules_hash", sa.String(64), nullable=True))
    op.create_table(
        "platform_incidents",
        sa.Column("event_id", sa.Uuid(), sa.ForeignKey("sync_events.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("snoozed_until", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("platform_incidents")
    op.drop_column("field_mappings", "validated_rules_hash")
