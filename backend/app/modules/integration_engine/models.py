from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TimestampMixin, UUIDPrimaryKeyMixin


class IntegrationConnection(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Canonical IntegrationConnection entity linking an org to a connector manifest."""

    __tablename__ = "integration_connections"
    __table_args__ = (
        UniqueConstraint("organization_id", "name", name="uq_integration_conn_org_name"),
        Index("ix_integration_conn_org_status", "organization_id", "status"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    connector_manifest_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("connector_manifests.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    auth_method: Mapped[str] = mapped_column(String(64), nullable=False)
    base_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    is_test_provider: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=15)
    max_response_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=5_242_880)
    rate_limit_rpm: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    health_status: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    last_health_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra_config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)


class IntegrationDefinition(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Versioned configurable integration definition (endpoints, schemas, pagination, errors)."""

    __tablename__ = "integration_definitions"
    __table_args__ = (
        UniqueConstraint("connection_id", "version", name="uq_integration_def_conn_ver"),
        Index("ix_integration_def_org_conn", "organization_id", "connection_id"),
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
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    base_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    default_headers: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict)
    default_query_params: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict)
    auth_reference: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    resources: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    pagination_rules: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    rate_limit_settings: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    timeout_settings: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    error_mappings: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict)
    openapi_source_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    is_validated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    validation_errors: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
