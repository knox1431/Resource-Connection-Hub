from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TimestampMixin, UUIDPrimaryKeyMixin, utcnow


class OwnershipPolicy(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Canonical OwnershipPolicy defining source-of-truth rules per entity and optional field."""

    __tablename__ = "ownership_policies"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "entity_type", "field_name", name="uq_ownership_org_entity_field"
        ),
        Index("ix_ownership_org_entity", "organization_id", "entity_type"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    field_name: Mapped[str] = mapped_column(String(120), nullable=False, default="*")
    strategy: Mapped[str] = mapped_column(
        String(32), nullable=False
    )  # authoritative_source | source_priority | safe_lww | manual_review | explicit_merge
    authoritative_connection_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("integration_connections.id", ondelete="SET NULL"), nullable=True
    )
    priority_connection_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    merge_rule: Mapped[str | None] = mapped_column(String(64), nullable=True)  # prefer_non_null | keep_existing | max_numeric
    require_reliable_timestamp: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    block_silent_overwrite: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class OwnershipConflict(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persisted conflict queue entry for manual operator/approver review and resolution."""

    __tablename__ = "ownership_conflicts"
    __table_args__ = (Index("ix_ownership_conflicts_org_status", "organization_id", "status"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(128), nullable=False)
    field_name: Mapped[str] = mapped_column(String(120), nullable=False)
    existing_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    incoming_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    existing_source_connection_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    incoming_source_connection_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    policy_strategy: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")  # open | resolved
    resolution_action: Mapped[str | None] = mapped_column(String(32), nullable=True)  # keep_existing | accept_incoming | custom_value
    resolved_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    resolved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
