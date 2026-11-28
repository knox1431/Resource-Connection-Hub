from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TimestampMixin, UUIDPrimaryKeyMixin, utcnow


class DiscoveredCapability(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persisted resource schema & operation capabilities discovered or explicitly configured."""

    __tablename__ = "discovered_capabilities"
    __table_args__ = (
        UniqueConstraint("connection_id", "resource_name", name="uq_discovered_cap_conn_res"),
        Index("ix_discovered_cap_org_conn", "organization_id", "connection_id"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("integration_connections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    resource_name: Mapped[str] = mapped_column(String(120), nullable=False)
    discovery_source: Mapped[str] = mapped_column(String(32), nullable=False)  # api_metadata | explicit_config
    metadata_available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    endpoint_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    fields: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    relationships: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    supported_operations: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    unsupported_operations: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    supports_read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    supports_write: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    supports_delete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
