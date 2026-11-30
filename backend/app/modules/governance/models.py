from __future__ import annotations

from decimal import Decimal
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TimestampMixin, UUIDPrimaryKeyMixin, utcnow


class DataGovernancePolicy(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Per-organization, per-entity data governance, minimization, retention, and AI authorization rules."""

    __tablename__ = "data_governance_policies"
    __table_args__ = (
        UniqueConstraint("organization_id", "entity_type", name="uq_gov_policy_org_entity"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    field_sync_policies: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    sensitive_field_exclusions: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    retention_days: Mapped[int] = mapped_column(Integer, nullable=False, default=365)
    audit_retention_days: Mapped[int] = mapped_column(Integer, nullable=False, default=730)
    ai_processing_authorized: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    ai_allowed_purposes: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)


class DataAccessLog(UUIDPrimaryKeyMixin, Base):
    """Tracks governed data exports, deletions, and regulated reads."""

    __tablename__ = "data_access_logs"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)  # export | delete | read
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    record_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    purpose: Mapped[str] = mapped_column(String(200), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    accessed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class DeletionRequest(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Tenant-scoped data deletion request ticket reviewed and approved by Platform Super Admin."""

    __tablename__ = "deletion_requests"

    ticket_reference: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    scope_type: Mapped[str] = mapped_column(
        String(32), nullable=False
    )  # entity | connection | tenant_canonical_data
    entity_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    connection_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", index=True
    )  # pending | approved | rejected | executing | resolved | failed
    reviewed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    review_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    execution_summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class HistoricalBusinessEvent(UUIDPrimaryKeyMixin, Base):
    """Append-only historical business event log across sales, product, inventory, and procurement."""

    __tablename__ = "historical_business_events"
    __table_args__ = (
        UniqueConstraint("organization_id", "idempotency_key", name="uq_hist_event_org_idem"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    domain: Mapped[str] = mapped_column(String(32), nullable=False)  # sales | product | inventory | procurement
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    canonical_entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    canonical_entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    product_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    location_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    sku: Mapped[str | None] = mapped_column(String(120), nullable=True)
    source_connection_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    provider_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    external_record_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    collection_method: Mapped[str] = mapped_column(String(32), nullable=False, default="sync")
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(16), nullable=False, default="1.0")
    observation_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    is_late_event: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    original_unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    normalized_unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(16), nullable=True)
    data_quality_status: Mapped[str] = mapped_column(String(24), nullable=False, default="valid")
    quality_issues: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


class InventorySnapshot(UUIDPrimaryKeyMixin, Base):
    """Time-series inventory snapshot per product, location, and observation timestamp."""

    __tablename__ = "inventory_snapshots"
    __table_args__ = (
        UniqueConstraint("organization_id", "idempotency_key", name="uq_inv_snap_org_idem"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    product_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    location_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    sku: Mapped[str | None] = mapped_column(String(120), nullable=True)
    on_hand_qty: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    reserved_qty: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    available_qty: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    incoming_qty: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    damaged_qty: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    blocked_qty: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False, default=Decimal("0"))
    original_unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    normalized_unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_connection_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    provider_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    external_record_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    collection_method: Mapped[str] = mapped_column(String(32), nullable=False, default="snapshot")
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    observation_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    data_quality_status: Mapped[str] = mapped_column(String(24), nullable=False, default="valid")
    quality_issues: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)


class DeletionTombstone(UUIDPrimaryKeyMixin, Base):
    """Prevents approved deleted records from silently re-appearing via sync or historical backfill."""

    __tablename__ = "deletion_tombstones"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    canonical_entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    canonical_entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    connection_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    external_record_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    ticket_reference: Mapped[str] = mapped_column(String(32), nullable=False)
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
