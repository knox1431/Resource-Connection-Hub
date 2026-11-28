"""Module 5: canonical business data model and data governance tables

Revision ID: 0006_module5_canonical_gov
Revises: 0005_module4_discovery
Create Date: 2026-11-28
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0006_module5_canonical_gov"
down_revision: Union[str, None] = "0005_module4_discovery"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _ext_cols() -> list[sa.Column]:
    return [
        sa.Column("schema_version", sa.String(length=32), nullable=False, server_default="1.0.0"),
        sa.Column("provenance", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("extensions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("unknown_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "customers",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("customer_code", sa.String(length=120), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=True),
        sa.Column("currency", sa.String(length=16), nullable=False, server_default="USD"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        *_ext_cols(),
    )
    op.create_index("ix_customers_organization_id", "customers", ["organization_id"])
    op.create_index("ix_customers_org_code", "customers", ["organization_id", "customer_code"])

    op.create_table(
        "products",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sku", sa.String(length=120), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("unit_cost", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("currency", sa.String(length=16), nullable=False, server_default="USD"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        *_ext_cols(),
        sa.UniqueConstraint("organization_id", "sku", name="uq_product_org_sku"),
    )
    op.create_index("ix_products_organization_id", "products", ["organization_id"])

    op.create_table(
        "inventory_locations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("code", sa.String(length=120), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("location_type", sa.String(length=64), nullable=False, server_default="warehouse"),
        *_ext_cols(),
        sa.UniqueConstraint("organization_id", "code", name="uq_inv_loc_org_code"),
    )
    op.create_index("ix_inventory_locations_organization_id", "inventory_locations", ["organization_id"])

    op.create_table(
        "inventory_balances",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("products.id", ondelete="CASCADE"), nullable=False),
        sa.Column("location_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("inventory_locations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("on_hand_qty", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("reserved_qty", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("available_qty", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("as_of_timestamp", sa.DateTime(timezone=True), nullable=False),
        *_ext_cols(),
        sa.UniqueConstraint("organization_id", "product_id", "location_id", name="uq_inv_balance_org_prod_loc"),
    )
    op.create_index("ix_inventory_balances_organization_id", "inventory_balances", ["organization_id"])
    op.create_index("ix_inventory_balances_product_id", "inventory_balances", ["product_id"])
    op.create_index("ix_inventory_balances_location_id", "inventory_balances", ["location_id"])

    op.create_table(
        "stock_movements",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("products.id", ondelete="CASCADE"), nullable=False),
        sa.Column("location_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("inventory_locations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("movement_type", sa.String(length=64), nullable=False),
        sa.Column("quantity_delta", sa.Numeric(14, 4), nullable=False),
        sa.Column("reference_type", sa.String(length=64), nullable=True),
        sa.Column("reference_id", sa.String(length=128), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        *_ext_cols(),
    )
    op.create_index("ix_stock_movements_organization_id", "stock_movements", ["organization_id"])

    op.create_table(
        "sales_orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("customers.id", ondelete="SET NULL"), nullable=True),
        sa.Column("order_number", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=64), nullable=False, server_default="confirmed"),
        sa.Column("total_amount", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("currency", sa.String(length=16), nullable=False, server_default="USD"),
        sa.Column("ordered_at", sa.DateTime(timezone=True), nullable=False),
        *_ext_cols(),
        sa.UniqueConstraint("organization_id", "order_number", name="uq_sales_order_org_num"),
    )
    op.create_index("ix_sales_orders_organization_id", "sales_orders", ["organization_id"])

    op.create_table(
        "sales_order_lines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sales_order_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sales_orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("products.id", ondelete="SET NULL"), nullable=True),
        sa.Column("sku", sa.String(length=120), nullable=False),
        sa.Column("quantity", sa.Numeric(14, 4), nullable=False),
        sa.Column("unit_price", sa.Numeric(14, 4), nullable=False, server_default="0"),
        *_ext_cols(),
    )
    op.create_index("ix_sales_order_lines_organization_id", "sales_order_lines", ["organization_id"])
    op.create_index("ix_sales_order_lines_sales_order_id", "sales_order_lines", ["sales_order_id"])

    op.create_table(
        "reservations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sales_order_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sales_orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("products.id", ondelete="CASCADE"), nullable=False),
        sa.Column("location_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("inventory_locations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("quantity", sa.Numeric(14, 4), nullable=False),
        sa.Column("status", sa.String(length=64), nullable=False, server_default="pending"),
        sa.Column("external_reservation_ref", sa.String(length=200), nullable=True),
        *_ext_cols(),
    )
    op.create_index("ix_reservations_organization_id", "reservations", ["organization_id"])

    op.create_table(
        "vendors",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("vendor_code", sa.String(length=120), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("contact_email", sa.String(length=320), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        *_ext_cols(),
        sa.UniqueConstraint("organization_id", "vendor_code", name="uq_vendor_org_code"),
    )
    op.create_index("ix_vendors_organization_id", "vendors", ["organization_id"])

    op.create_table(
        "purchase_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sales_order_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sales_orders.id", ondelete="SET NULL"), nullable=True),
        sa.Column("vendor_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("vendors.id", ondelete="SET NULL"), nullable=True),
        sa.Column("request_number", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=64), nullable=False, server_default="pending_approval"),
        sa.Column("total_estimated_amount", sa.Numeric(14, 4), nullable=False, server_default="0"),
        sa.Column("currency", sa.String(length=16), nullable=False, server_default="USD"),
        sa.Column("approved_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        *_ext_cols(),
        sa.UniqueConstraint("organization_id", "request_number", name="uq_pr_org_num"),
    )
    op.create_index("ix_purchase_requests_organization_id", "purchase_requests", ["organization_id"])

    op.create_table(
        "purchase_request_lines",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("purchase_request_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("purchase_requests.id", ondelete="CASCADE"), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("products.id", ondelete="SET NULL"), nullable=True),
        sa.Column("sku", sa.String(length=120), nullable=False),
        sa.Column("quantity", sa.Numeric(14, 4), nullable=False),
        sa.Column("estimated_unit_cost", sa.Numeric(14, 4), nullable=False, server_default="0"),
        *_ext_cols(),
    )
    op.create_index("ix_purchase_request_lines_organization_id", "purchase_request_lines", ["organization_id"])

    op.create_table(
        "purchase_order_references",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("purchase_request_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("purchase_requests.id", ondelete="SET NULL"), nullable=True),
        sa.Column("vendor_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("vendors.id", ondelete="SET NULL"), nullable=True),
        sa.Column("po_number", sa.String(length=120), nullable=False),
        sa.Column("external_po_id", sa.String(length=200), nullable=True),
        sa.Column("status", sa.String(length=64), nullable=False, server_default="submitted"),
        *_ext_cols(),
        sa.UniqueConstraint("organization_id", "po_number", name="uq_po_ref_org_num"),
    )
    op.create_index("ix_purchase_order_references_organization_id", "purchase_order_references", ["organization_id"])

    op.create_table(
        "goods_receipts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("purchase_order_reference_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("purchase_order_references.id", ondelete="SET NULL"), nullable=True),
        sa.Column("location_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("inventory_locations.id", ondelete="SET NULL"), nullable=True),
        sa.Column("receipt_number", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=64), nullable=False, server_default="received"),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        *_ext_cols(),
        sa.UniqueConstraint("organization_id", "receipt_number", name="uq_gr_org_num"),
    )
    op.create_index("ix_goods_receipts_organization_id", "goods_receipts", ["organization_id"])

    op.create_table(
        "external_record_links",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("connection_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("integration_connections.id", ondelete="CASCADE"), nullable=False),
        sa.Column("canonical_entity_type", sa.String(length=64), nullable=False),
        sa.Column("canonical_entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("external_resource", sa.String(length=120), nullable=False),
        sa.Column("external_record_id", sa.String(length=256), nullable=False),
        sa.Column("provider_reference", sa.String(length=512), nullable=True),
        sa.Column("last_synced_hash", sa.String(length=64), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "organization_id",
            "connection_id",
            "external_resource",
            "external_record_id",
            name="uq_ext_link_org_conn_res_id",
        ),
    )
    op.create_index("ix_external_record_links_organization_id", "external_record_links", ["organization_id"])
    op.create_index("ix_ext_link_canonical", "external_record_links", ["organization_id", "canonical_entity_type", "canonical_entity_id"])

    op.create_table(
        "data_governance_policies",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("field_sync_policies", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("sensitive_field_exclusions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("retention_days", sa.Integer(), nullable=False, server_default="365"),
        sa.Column("audit_retention_days", sa.Integer(), nullable=False, server_default="730"),
        sa.Column("ai_processing_authorized", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("ai_allowed_purposes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("organization_id", "entity_type", name="uq_gov_policy_org_entity"),
    )
    op.create_index("ix_data_governance_policies_organization_id", "data_governance_policies", ["organization_id"])

    op.create_table(
        "data_access_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("record_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("purpose", sa.String(length=200), nullable=False),
        sa.Column("correlation_id", sa.String(length=128), nullable=False),
        sa.Column("accessed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_data_access_logs_organization_id", "data_access_logs", ["organization_id"])


def downgrade() -> None:
    for tbl in [
        "data_access_logs",
        "data_governance_policies",
        "external_record_links",
        "goods_receipts",
        "purchase_order_references",
        "purchase_request_lines",
        "purchase_requests",
        "vendors",
        "reservations",
        "sales_order_lines",
        "sales_orders",
        "stock_movements",
        "inventory_balances",
        "inventory_locations",
        "products",
        "customers",
    ]:
        op.drop_table(tbl)
