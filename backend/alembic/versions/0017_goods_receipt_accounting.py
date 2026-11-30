"""Add goods receipt line accounting fields, constraints, and receipt StockMovement unique index.

Revision ID: 0017_goods_receipt_accounting
Revises: 0016_multiline_order_schema
Create Date: 2026-11-29
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017_goods_receipt_accounting"
down_revision = "0016_multiline_order_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "goods_receipt_lines",
        sa.Column("damaged_quantity", sa.Numeric(14, 4), nullable=False, server_default="0"),
    )
    op.add_column(
        "goods_receipt_lines",
        sa.Column("accounting_status", sa.String(length=32), nullable=False, server_default="pending"),
    )
    op.add_column(
        "goods_receipt_lines",
        sa.Column("accounted_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_check_constraint(
        "ck_grl_received_nonneg",
        "goods_receipt_lines",
        "received_quantity >= 0",
    )
    op.create_check_constraint(
        "ck_grl_accepted_nonneg",
        "goods_receipt_lines",
        "accepted_quantity IS NULL OR accepted_quantity >= 0",
    )
    op.create_check_constraint(
        "ck_grl_rejected_nonneg",
        "goods_receipt_lines",
        "rejected_quantity IS NULL OR rejected_quantity >= 0",
    )
    op.create_check_constraint(
        "ck_grl_damaged_nonneg",
        "goods_receipt_lines",
        "damaged_quantity >= 0",
    )

    op.create_index(
        "uq_stock_movement_receipt_line",
        "stock_movements",
        ["organization_id", "reference_type", "reference_id"],
        unique=True,
        postgresql_where=sa.text(
            "movement_type = 'receipt' AND reference_type = 'goods_receipt_line' AND reference_id IS NOT NULL"
        ),
    )


def downgrade() -> None:
    op.drop_index("uq_stock_movement_receipt_line", table_name="stock_movements")
    op.drop_constraint("ck_grl_damaged_nonneg", "goods_receipt_lines", type_="check")
    op.drop_constraint("ck_grl_rejected_nonneg", "goods_receipt_lines", type_="check")
    op.drop_constraint("ck_grl_accepted_nonneg", "goods_receipt_lines", type_="check")
    op.drop_constraint("ck_grl_received_nonneg", "goods_receipt_lines", type_="check")
    op.drop_column("goods_receipt_lines", "accounted_at")
    op.drop_column("goods_receipt_lines", "accounting_status")
    op.drop_column("goods_receipt_lines", "damaged_quantity")
