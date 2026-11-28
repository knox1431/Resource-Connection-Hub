"""Phase 5C: Canonical schema expansion (Contact, PurchaseOrderLine, GoodsReceiptLine, additive columns)

Revision ID: 0011_phase5c_canonical_expansion
Revises: 0010_module9_workflow
Create Date: 2026-11-28
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0011_phase5c_canonical_expansion"
down_revision: Union[str, None] = "0010_module9_workflow"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. New canonical tables
    op.create_table(
        "contacts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("customers.id", ondelete="SET NULL"), nullable=True),
        sa.Column("first_name", sa.String(length=120), nullable=True),
        sa.Column("last_name", sa.String(length=120), nullable=True),
        sa.Column("full_name", sa.String(length=255), nullable=True),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("phone", sa.String(length=64), nullable=True),
        sa.Column("job_title", sa.String(length=120), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("schema_version", sa.String(length=32), nullable=False, server_default="1.0.0"),
        sa.Column("provenance", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("extensions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("unknown_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_contacts_organization_id", "contacts", ["organization_id"])
    op.create_index("ix_contacts_customer_id", "contacts", ["customer_id"])
    op.create_index("ix_contacts_org_email", "contacts", ["organization_id", "email"])

    op.create_table(
        "purchase_order_lines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("purchase_order_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("purchase_order_references.id", ondelete="CASCADE"), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("products.id", ondelete="SET NULL"), nullable=True),
        sa.Column("sku", sa.String(length=120), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("quantity", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("uom", sa.String(length=64), nullable=True),
        sa.Column("unit_price", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("line_total", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("schema_version", sa.String(length=32), nullable=False, server_default="1.0.0"),
        sa.Column("provenance", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("extensions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("unknown_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_purchase_order_lines_organization_id", "purchase_order_lines", ["organization_id"])
    op.create_index("ix_purchase_order_lines_purchase_order_id", "purchase_order_lines", ["purchase_order_id"])
    op.create_index("ix_purchase_order_lines_product_id", "purchase_order_lines", ["product_id"])

    op.create_table(
        "goods_receipt_lines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("goods_receipt_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("goods_receipts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("purchase_order_line_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("purchase_order_lines.id", ondelete="SET NULL"), nullable=True),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("products.id", ondelete="SET NULL"), nullable=True),
        sa.Column("sku", sa.String(length=120), nullable=True),
        sa.Column("received_quantity", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("accepted_quantity", sa.Numeric(14, 4), nullable=True),
        sa.Column("rejected_quantity", sa.Numeric(14, 4), nullable=True),
        sa.Column("uom", sa.String(length=64), nullable=True),
        sa.Column("schema_version", sa.String(length=32), nullable=False, server_default="1.0.0"),
        sa.Column("provenance", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("extensions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("unknown_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_goods_receipt_lines_organization_id", "goods_receipt_lines", ["organization_id"])
    op.create_index("ix_goods_receipt_lines_goods_receipt_id", "goods_receipt_lines", ["goods_receipt_id"])
    op.create_index("ix_goods_receipt_lines_purchase_order_line_id", "goods_receipt_lines", ["purchase_order_line_id"])
    op.create_index("ix_goods_receipt_lines_product_id", "goods_receipt_lines", ["product_id"])

    # 2. Additive columns on existing canonical tables
    op.add_column("products", sa.Column("description", sa.Text(), nullable=True))
    op.add_column("products", sa.Column("product_type", sa.String(length=64), nullable=True))
    op.add_column("products", sa.Column("uom", sa.String(length=64), nullable=True))
    op.add_column("products", sa.Column("sales_price", sa.Numeric(14, 4), nullable=True))

    op.add_column("inventory_locations", sa.Column("warehouse_code", sa.String(length=120), nullable=True))
    op.add_column("inventory_locations", sa.Column("company_code", sa.String(length=120), nullable=True))

    op.add_column("inventory_balances", sa.Column("uom", sa.String(length=64), nullable=True))

    op.add_column("vendors", sa.Column("phone", sa.String(length=64), nullable=True))
    op.add_column("vendors", sa.Column("address", sa.Text(), nullable=True))
    op.add_column("vendors", sa.Column("currency", sa.String(length=16), nullable=True))
    op.add_column("vendors", sa.Column("payment_terms", sa.String(length=120), nullable=True))

    op.add_column("purchase_order_references", sa.Column("currency", sa.String(length=16), nullable=True))
    op.add_column("purchase_order_references", sa.Column("total_amount", sa.Numeric(14, 4), nullable=True))
    op.add_column("purchase_order_references", sa.Column("approval_status", sa.String(length=64), nullable=True))
    op.add_column("purchase_order_references", sa.Column("expected_delivery_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("purchase_order_references", sa.Column("company_code", sa.String(length=120), nullable=True))

    op.add_column("goods_receipts", sa.Column("external_receipt_id", sa.String(length=200), nullable=True))
    op.add_column("goods_receipts", sa.Column("company_code", sa.String(length=120), nullable=True))


def downgrade() -> None:
    op.drop_column("goods_receipts", "company_code")
    op.drop_column("goods_receipts", "external_receipt_id")

    op.drop_column("purchase_order_references", "company_code")
    op.drop_column("purchase_order_references", "expected_delivery_at")
    op.drop_column("purchase_order_references", "approval_status")
    op.drop_column("purchase_order_references", "total_amount")
    op.drop_column("purchase_order_references", "currency")

    op.drop_column("vendors", "payment_terms")
    op.drop_column("vendors", "currency")
    op.drop_column("vendors", "address")
    op.drop_column("vendors", "phone")

    op.drop_column("inventory_balances", "uom")

    op.drop_column("inventory_locations", "company_code")
    op.drop_column("inventory_locations", "warehouse_code")

    op.drop_column("products", "sales_price")
    op.drop_column("products", "uom")
    op.drop_column("products", "product_type")
    op.drop_column("products", "description")

    op.drop_index("ix_goods_receipt_lines_product_id", table_name="goods_receipt_lines")
    op.drop_index("ix_goods_receipt_lines_purchase_order_line_id", table_name="goods_receipt_lines")
    op.drop_index("ix_goods_receipt_lines_goods_receipt_id", table_name="goods_receipt_lines")
    op.drop_index("ix_goods_receipt_lines_organization_id", table_name="goods_receipt_lines")
    op.drop_table("goods_receipt_lines")

    op.drop_index("ix_purchase_order_lines_product_id", table_name="purchase_order_lines")
    op.drop_index("ix_purchase_order_lines_purchase_order_id", table_name="purchase_order_lines")
    op.drop_index("ix_purchase_order_lines_organization_id", table_name="purchase_order_lines")
    op.drop_table("purchase_order_lines")

    op.drop_index("ix_contacts_org_email", table_name="contacts")
    op.drop_index("ix_contacts_customer_id", table_name="contacts")
    op.drop_index("ix_contacts_organization_id", table_name="contacts")
    op.drop_table("contacts")
