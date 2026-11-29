"""Phase 4G.2A multi-line order schema and reservation relationship foundations.

Revision ID: 0016_multiline_order_schema
Revises: 0015_stock_movement_release_uq
Create Date: 2026-11-29
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016_multiline_order_schema"
down_revision: str = "0015_stock_movement_release_uq"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sales_order_lines", sa.Column("line_number", sa.Integer(), nullable=True))
    op.add_column("sales_order_lines", sa.Column("uom", sa.String(length=64), nullable=True))
    op.create_check_constraint(
        "ck_so_line_qty_positive",
        "sales_order_lines",
        "quantity > 0",
    )
    op.create_check_constraint(
        "ck_so_line_unit_price_non_negative",
        "sales_order_lines",
        "unit_price >= 0",
    )
    op.create_check_constraint(
        "ck_so_line_number_positive",
        "sales_order_lines",
        "line_number IS NULL OR line_number >= 1",
    )
    op.create_index(
        "uq_so_line_org_order_line_num",
        "sales_order_lines",
        ["organization_id", "sales_order_id", "line_number"],
        unique=True,
        postgresql_where=sa.text("line_number IS NOT NULL"),
    )

    op.add_column(
        "reservations",
        sa.Column("sales_order_line_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "reservations",
        sa.Column("workflow_execution_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_reservations_sales_order_line_id",
        "reservations",
        "sales_order_lines",
        ["sales_order_line_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_reservations_workflow_execution_id",
        "reservations",
        "workflow_executions",
        ["workflow_execution_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_reservations_sales_order_line_id",
        "reservations",
        ["sales_order_line_id"],
    )
    op.create_index(
        "ix_reservations_workflow_execution_id",
        "reservations",
        ["workflow_execution_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_reservations_workflow_execution_id", table_name="reservations")
    op.drop_index("ix_reservations_sales_order_line_id", table_name="reservations")
    op.drop_constraint("fk_reservations_workflow_execution_id", "reservations", type_="foreignkey")
    op.drop_constraint("fk_reservations_sales_order_line_id", "reservations", type_="foreignkey")
    op.drop_column("reservations", "workflow_execution_id")
    op.drop_column("reservations", "sales_order_line_id")

    op.drop_index("uq_so_line_org_order_line_num", table_name="sales_order_lines")
    op.drop_constraint("ck_so_line_number_positive", "sales_order_lines", type_="check")
    op.drop_constraint("ck_so_line_unit_price_non_negative", "sales_order_lines", type_="check")
    op.drop_constraint("ck_so_line_qty_positive", "sales_order_lines", type_="check")
    op.drop_column("sales_order_lines", "uom")
    op.drop_column("sales_order_lines", "line_number")
