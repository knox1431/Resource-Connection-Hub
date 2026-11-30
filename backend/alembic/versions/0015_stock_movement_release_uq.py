"""Phase 4E partial unique index preventing duplicate release StockMovements per reservation.

Revision ID: 0015_stock_movement_release_uq
Revises: 0014_inv_balance_checks
Create Date: 2026-11-29
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0015_stock_movement_release_uq"
down_revision: str = "0014_inv_balance_checks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "uq_stock_movement_release_reservation",
        "stock_movements",
        ["organization_id", "reference_type", "reference_id"],
        unique=True,
        postgresql_where=sa.text(
            "movement_type = 'release' AND reference_type = 'reservation' AND reference_id IS NOT NULL"
        ),
    )


def downgrade() -> None:
    op.drop_index("uq_stock_movement_release_reservation", table_name="stock_movements")
