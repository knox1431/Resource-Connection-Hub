"""Phase 4D inventory balance non-negativity check constraints.

Revision ID: 0014_inv_balance_checks
Revises: 0013_user_refresh_tokens
Create Date: 2026-11-29
"""
from __future__ import annotations

from alembic import op

revision: str = "0014_inv_balance_checks"
down_revision: str = "0013_user_refresh_tokens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_check_constraint(
        "ck_inv_balance_on_hand_non_negative",
        "inventory_balances",
        "on_hand_qty >= 0",
    )
    op.create_check_constraint(
        "ck_inv_balance_reserved_non_negative",
        "inventory_balances",
        "reserved_qty >= 0",
    )
    op.create_check_constraint(
        "ck_inv_balance_available_non_negative",
        "inventory_balances",
        "available_qty >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_inv_balance_available_non_negative",
        "inventory_balances",
        type_="check",
    )
    op.drop_constraint(
        "ck_inv_balance_reserved_non_negative",
        "inventory_balances",
        type_="check",
    )
    op.drop_constraint(
        "ck_inv_balance_on_hand_non_negative",
        "inventory_balances",
        type_="check",
    )
