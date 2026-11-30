from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TimestampMixin, UUIDPrimaryKeyMixin, utcnow

CANONICAL_SCHEMA_VERSION = "1.0.0"


class CanonicalExtensibilityMixin:
    """Required canonical schema versioning, provenance, provider extensions, and unknown-field capture."""

    schema_version: Mapped[str] = mapped_column(
        String(32), nullable=False, default=CANONICAL_SCHEMA_VERSION
    )
    provenance: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    extensions: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    unknown_fields: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


class Customer(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "customers"
    __table_args__ = (Index("ix_customers_org_code", "organization_id", "customer_code"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    customer_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    currency: Mapped[str] = mapped_column(String(16), nullable=False, default="USD")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")


class Contact(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "contacts"
    __table_args__ = (Index("ix_contacts_org_email", "organization_id", "email"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    first_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    last_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    job_title: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")


class Product(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "products"
    __table_args__ = (UniqueConstraint("organization_id", "sku", name="uq_product_org_sku"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sku: Mapped[str] = mapped_column(String(120), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    product_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    uom: Mapped[str | None] = mapped_column(String(64), nullable=True)
    unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    sales_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    currency: Mapped[str] = mapped_column(String(16), nullable=False, default="USD")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")


class InventoryLocation(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "inventory_locations"
    __table_args__ = (UniqueConstraint("organization_id", "code", name="uq_inv_loc_org_code"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    code: Mapped[str] = mapped_column(String(120), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    location_type: Mapped[str] = mapped_column(String(64), nullable=False, default="warehouse")
    warehouse_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    company_code: Mapped[str | None] = mapped_column(String(120), nullable=True)


class InventoryBalance(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "inventory_balances"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "product_id", "location_id", name="uq_inv_balance_org_prod_loc"
        ),
        CheckConstraint("on_hand_qty >= 0", name="ck_inv_balance_on_hand_non_negative"),
        CheckConstraint("reserved_qty >= 0", name="ck_inv_balance_reserved_non_negative"),
        CheckConstraint("available_qty >= 0", name="ck_inv_balance_available_non_negative"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_locations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    on_hand_qty: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    reserved_qty: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    available_qty: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    uom: Mapped[str | None] = mapped_column(String(64), nullable=True)
    as_of_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class StockMovement(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "stock_movements"
    __table_args__ = (
        Index(
            "uq_stock_movement_release_reservation",
            "organization_id",
            "reference_type",
            "reference_id",
            unique=True,
            postgresql_where=text(
                "movement_type = 'release' AND reference_type = 'reservation' AND reference_id IS NOT NULL"
            ),
        ),
        Index(
            "uq_stock_movement_receipt_line",
            "organization_id",
            "reference_type",
            "reference_id",
            unique=True,
            postgresql_where=text(
                "movement_type = 'receipt' AND reference_type = 'goods_receipt_line' AND reference_id IS NOT NULL"
            ),
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_locations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    movement_type: Mapped[str] = mapped_column(String(64), nullable=False)  # receipt | issue | reservation | release | adjustment
    quantity_delta: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    reference_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reference_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class SalesOrder(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "sales_orders"
    __table_args__ = (
        UniqueConstraint("organization_id", "order_number", name="uq_sales_order_org_num"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    customer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    order_number: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(64), nullable=False, default="confirmed")
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(16), nullable=False, default="USD")
    ordered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class SalesOrderLine(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "sales_order_lines"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_so_line_qty_positive"),
        CheckConstraint("unit_price >= 0", name="ck_so_line_unit_price_non_negative"),
        CheckConstraint("line_number IS NULL OR line_number >= 1", name="ck_so_line_number_positive"),
        Index(
            "uq_so_line_org_order_line_num",
            "organization_id",
            "sales_order_id",
            "line_number",
            unique=True,
            postgresql_where=text("line_number IS NOT NULL"),
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sales_order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sales_orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    line_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    sku: Mapped[str] = mapped_column(String(120), nullable=False)
    uom: Mapped[str | None] = mapped_column(String(64), nullable=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))


class Reservation(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "reservations"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sales_order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sales_orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sales_order_line_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sales_order_lines.id", ondelete="SET NULL"), nullable=True, index=True
    )
    workflow_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workflow_executions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True
    )
    location_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_locations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    status: Mapped[str] = mapped_column(String(64), nullable=False, default="pending")  # pending | confirmed | failed | released | uncertain
    external_reservation_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)


class Vendor(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "vendors"
    __table_args__ = (UniqueConstraint("organization_id", "vendor_code", name="uq_vendor_org_code"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    vendor_code: Mapped[str] = mapped_column(String(120), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    contact_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(16), nullable=True)
    payment_terms: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")


class PurchaseRequest(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "purchase_requests"
    __table_args__ = (UniqueConstraint("organization_id", "request_number", name="uq_pr_org_num"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sales_order_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sales_orders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    vendor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("vendors.id", ondelete="SET NULL"), nullable=True, index=True
    )
    request_number: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(64), nullable=False, default="pending_approval")
    total_estimated_amount: Mapped[Decimal] = mapped_column(
        Numeric(14, 4), nullable=False, default=Decimal("0")
    )
    currency: Mapped[str] = mapped_column(String(16), nullable=False, default="USD")
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PurchaseRequestLine(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "purchase_request_lines"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    purchase_request_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("purchase_requests.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    sku: Mapped[str] = mapped_column(String(120), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    estimated_unit_cost: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))


class PurchaseOrderReference(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "purchase_order_references"
    __table_args__ = (UniqueConstraint("organization_id", "po_number", name="uq_po_ref_org_num"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    purchase_request_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("purchase_requests.id", ondelete="SET NULL"), nullable=True, index=True
    )
    vendor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("vendors.id", ondelete="SET NULL"), nullable=True, index=True
    )
    po_number: Mapped[str] = mapped_column(String(120), nullable=False)
    external_po_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(64), nullable=False, default="submitted")
    currency: Mapped[str | None] = mapped_column(String(16), nullable=True)
    total_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    approval_status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expected_delivery_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    company_code: Mapped[str | None] = mapped_column(String(120), nullable=True)


class PurchaseOrderLine(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "purchase_order_lines"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    purchase_order_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("purchase_order_references.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    sku: Mapped[str | None] = mapped_column(String(120), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    uom: Mapped[str | None] = mapped_column(String(64), nullable=True)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))


class GoodsReceipt(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "goods_receipts"
    __table_args__ = (UniqueConstraint("organization_id", "receipt_number", name="uq_gr_org_num"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    purchase_order_reference_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("purchase_order_references.id", ondelete="SET NULL"), nullable=True, index=True
    )
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inventory_locations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    receipt_number: Mapped[str] = mapped_column(String(120), nullable=False)
    external_receipt_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(64), nullable=False, default="received")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    company_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class GoodsReceiptLine(UUIDPrimaryKeyMixin, TimestampMixin, CanonicalExtensibilityMixin, Base):
    __tablename__ = "goods_receipt_lines"
    __table_args__ = (
        CheckConstraint("received_quantity >= 0", name="ck_grl_received_nonneg"),
        CheckConstraint(
            "accepted_quantity IS NULL OR accepted_quantity >= 0",
            name="ck_grl_accepted_nonneg",
        ),
        CheckConstraint(
            "rejected_quantity IS NULL OR rejected_quantity >= 0",
            name="ck_grl_rejected_nonneg",
        ),
        CheckConstraint("damaged_quantity >= 0", name="ck_grl_damaged_nonneg"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    goods_receipt_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("goods_receipts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    purchase_order_line_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("purchase_order_lines.id", ondelete="SET NULL"), nullable=True, index=True
    )
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    sku: Mapped[str | None] = mapped_column(String(120), nullable=True)
    received_quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    accepted_quantity: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    rejected_quantity: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    damaged_quantity: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    uom: Mapped[str | None] = mapped_column(String(64), nullable=True)
    accounting_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    accounted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ExternalRecordLink(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Preserves external record identity and provider references for canonical entities."""

    __tablename__ = "external_record_links"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "connection_id",
            "external_resource",
            "external_record_id",
            name="uq_ext_link_org_conn_res_id",
        ),
        Index("ix_ext_link_canonical", "organization_id", "canonical_entity_type", "canonical_entity_id"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("integration_connections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    canonical_entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    canonical_entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    external_resource: Mapped[str] = mapped_column(String(120), nullable=False)
    external_record_id: Mapped[str] = mapped_column(String(256), nullable=False)
    provider_reference: Mapped[str | None] = mapped_column(String(512), nullable=True)
    last_synced_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


IDENTITY_AMBIGUITY_STATUSES: tuple[str, ...] = (
    "open",
    "linked",
    "created_new",
    "dismissed",
)

IDENTITY_AMBIGUITY_ENTITY_TYPES: tuple[str, ...] = (
    "customer",
    "contact",
    "product",
    "vendor",
    "inventory_location",
    "inventory_balance",
    "sales_order",
    "purchase_order_reference",
    "purchase_order_line",
    "goods_receipt",
    "goods_receipt_line",
)

IDENTITY_AMBIGUITY_REASONS: tuple[str, ...] = (
    "unverified_email_match",
    "ambiguous_email_match",
    "ambiguous_name_match",
    "ambiguous_sku_match",
    "ambiguous_vendor_code_match",
    "cross_provider_candidate_conflict",
    "manual_review_required",
)


class IdentityAmbiguity(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persists unresolved or manually reviewed cross-provider identity ambiguities."""

    __tablename__ = "identity_ambiguities"
    __table_args__ = (
        CheckConstraint(
            "status IN ('open', 'linked', 'created_new', 'dismissed')",
            name="ck_identity_ambiguities_status",
        ),
        CheckConstraint(
            "canonical_entity_type IN ("
            "'customer', 'contact', 'product', 'vendor', "
            "'inventory_location', 'inventory_balance', 'sales_order', "
            "'purchase_order_reference', 'purchase_order_line', "
            "'goods_receipt', 'goods_receipt_line'"
            ")",
            name="ck_identity_ambiguities_entity_type",
        ),
        Index(
            "uq_identity_ambiguity_open_record",
            "organization_id",
            "connection_id",
            "external_resource",
            "external_record_id",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
        Index("ix_identity_ambiguities_org_status", "organization_id", "status"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("integration_connections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    canonical_entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    external_resource: Mapped[str] = mapped_column(String(120), nullable=False)
    external_record_id: Mapped[str] = mapped_column(String(256), nullable=False)
    candidate_entity_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    incoming_payload_summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    match_reason: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    resolved_canonical_entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    resolved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
