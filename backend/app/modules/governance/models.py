from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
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
